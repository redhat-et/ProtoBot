#!/usr/bin/env python3
"""Fail if a skill's frontmatter description omits an enumerated operation.

Used as the ``skill-frontmatter`` local pre-commit hook, triggered on
``.agents/skills/<name>/SKILL.md``. The skill-authoring skill's "Rules for
creating or modifying skill files" Rule 3 (issue #389 moved this rule out of
``AGENTS.md`` into
``.agents/skills/skill-authoring/SKILL.md``) requires that a skill's
frontmatter ``description`` "enumerate skill-body operations, lifecycle
transitions, and diagnostic or hook rejection triggers"; an omission is a
defect. Relying on a review agent to compare prose against shell commands
in a skill body proved unreliable (issue #762): across six review runs on
pull request #719, ``fullsend-ai-review`` did not flag that the
``pull-request`` and ``rebase-pr`` skills' descriptions omitted the
preflight, ancestry, and lease-checked push operations their bodies had
just gained. ``skillsaw`` 0.23.0, which already runs as a gate hook
(``.pre-commit-config.yaml``), has no rule for description completeness
either, so this check closes a gap neither the LLM reviewer nor the
existing deterministic linter covers.

This check does not parse shell commands out of a skill body and guess a
corresponding English term -- a prior proposal the human triage on #762
rejected: that rule "needs judgment about synonyms. A skill can pass with
the wrong words, or fail with correct words." Instead,
``REQUIRED_DESCRIPTION_TERMS`` below is a hand-maintained table mapping
each skill directory name to the substrings its description must contain,
checked case-insensitively against the rendered (whitespace-normalized)
``description`` string. Every skill directory under ``.agents/skills/``
must have an entry, even an empty one (``()``) for a skill whose body has
no operations beyond prose; a skill discovered with no entry fails the
check, so a maintainer must decide on its required terms instead of
silently defaulting to a pass.

Maintaining the table:

* Adding a skill: add a ``"<directory-name>": (...)`` entry here, picking
  terms from the words its own frontmatter description already uses to
  name its operations.
* Adding an operation to an existing skill's body (for example a new git
  subcommand in a bash block): add a short descriptive term for it to
  both the skill's frontmatter description and this table's tuple for
  that skill. This check only verifies the two stay consistent with each
  other; it cannot discover that an operation gained no term in either
  place because no one updated the table.

A required term is matched with a word-boundary regex, not a plain
substring check (issue #803): a hand-written substring scan let the
prose fragment "already ... stalemate" satisfy the unrelated required
terms "ready" and "stale" purely because one word embeds the other.
``_term_pattern`` below disallows a letter, digit, or underscore
immediately before or after a match (so ``ready`` cannot match inside
``already``), while still tolerating two forms real skills rely on: a
term prefixed by CLI-flag dashes (``--force-with-lease`` satisfies the
table entry ``force-with-lease``) and a term pluralized with a
trailing ``s`` (``dry-runs`` satisfies ``dry-run``). Hyphens are not
treated as boundary characters, which is what lets the leading ``--``
pass; only letters, digits, and underscores block a match.

Besides the declared-term check, this validates the Adapter Contract
(``docs/architecture/agent-harness/``): frontmatter must stay harness-
agnostic, containing only ``name`` and ``description`` -- a harness-
specific key such as ``tools`` or ``user-invocable`` is rejected -- and
``name`` must equal the skill's directory basename.

A hand-maintained table entry can also go stale in the other direction
(issue #885): a skill body gains a new numbered rule, but nobody adds a
corresponding term to ``REQUIRED_DESCRIPTION_TERMS``, so the table silently
stops enforcing coverage of the new rule even though every term it does
list still matches the description. This happened to the
``specification-hierarchy`` entry after pull request #865: its table kept
3 terms while its skill body grew to 6 numbered rules. Rather than parse
rule prose and guess a matching English term -- the synonym-guessing
approach issue #762 already rejected -- ``count_numbered_rule_items``
counts how many numbered rule items appear under a heading whose text
contains "rule"/"rules" (the convention this repository's governed skills
and ``AGENTS.md`` use, e.g. "## Rules for creating or modifying
specification documents"), and ``check_skill_file`` fails when that count
exceeds the skill's declared term count. A skill's table should therefore
declare exactly one term per numbered rule: that keeps the comparison
tight enough that removing any single term drops the count below the rule
count and trips the check, rather than hiding behind slack headroom from
extra terms. A numbered list under an unrelated heading (for example
``board-tidy``'s "## Step 1: ..." sections) is not counted, because only
the heading text signals a governance-rule list, not the list's own
numbered formatting -- which this check counts whether or not each item
uses a bold lead (issue #906): a prior version of this pattern required a
bold lead, so ``eliciting-requirements``'s 8 plain-text numbered
operating rules counted as zero and evaded coverage entirely.

Frontmatter delimiter extraction is shared with ``scripts/frontmatter.py``
so a future checker for ``.fullsend/agents/*.md`` frontmatter (issue #748)
can reuse the same parser instead of re-deriving it.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("ERROR: PyYAML is required but not installed.")

try:
    from frontmatter import split_frontmatter
except ImportError:  # imported as ``scripts.<module>``
    from scripts.frontmatter import split_frontmatter

REPO_ROOT = Path(__file__).resolve().parent.parent

# A skill file path, relative to the repository root:
# .agents/skills/<name>/SKILL.md. The directory segment excludes "/" so a
# nested path cannot smuggle in a different skill name. Mirrors the hook
# ``files:`` trigger in .pre-commit-config.yaml.
SKILL_FILE_PATTERN = re.compile(r"^\.agents/skills/(?P<name>[^/]+)/SKILL\.md$")

# The only frontmatter keys the Adapter Contract allows a Toolkit skill to
# declare (docs/architecture/agent-harness/). A harness-specific key (for
# example "tools" or "user-invocable") is rejected.
ALLOWED_FRONTMATTER_KEYS = frozenset({"name", "description"})

# See the module docstring's "Maintaining the table" for how to update
# this. Every directory under .agents/skills/ must have an entry.
REQUIRED_DESCRIPTION_TERMS: dict[str, tuple[str, ...]] = {
    "adr-risk-governance": (
        "accepted risks",
        "residual uncertainty",
        "executed-methods-only",
    ),
    "adr-supersession": (
        "superseding",
        "amending",
        "subsection",
        "verification table evidence",
        "reviewing a supersession clause",
        "check_adr_amendments.py",
    ),
    "board-tidy": ("project board", "ready", "stale"),
    "code-stages": (
        "specification-class pr",
        "split gate",
        "check_validator_spec_parity.py",
    ),
    "drafting-specifications": ("review checkpoints", "ears candidates"),
    # One term per Operating Rule in .agents/skills/eliciting-requirements/
    # SKILL.md (issue #906), reusing each rule's own wording: intended
    # behavior (rule 1), kinds of information (rule 2), system boundary
    # (rule 3), ears requirements/shall (rule 4), focused questions
    # (rule 5), verification contracts/readiness gate (rule 6), supporting
    # suggestions (rule 7), host metadata (rule 8).
    "eliciting-requirements": (
        "intended behavior",
        "kinds of information",
        "system boundary",
        "ears requirements",
        "focused questions",
        "verification contracts",
        "supporting suggestions",
        "host metadata",
    ),
    "issue-audit": ("implementation gaps", "milestone gap analysis"),
    "issue-sync": ("missing issues", "blocking relationships", "tracking-issue"),
    "protected-paths": (
        "review_protected_paths",
        "taxonomy.go",
        "harness-integrity",
    ),
    "pull-request": ("force-with-lease", "ancestry", "auto-merge"),
    "rebase-pr": ("force-with-lease", "ancestry", "worktree"),
    "review-pr": (
        "structured process",
        "comment format",
        "gh pr checks",
        "check_spec_validator.py",
        "unresolved base",
        "check_adr_amendments.py",
        "requirement evidence adequacy standards",
        "check_baseline_ratchet.py",
        "sibling-entry terminology",
        "skill frontmatter completeness",
        "split-gate workflow validity",
        "review-<PR number>.md",
    ),
    "single-pr-repairability": (
        "diff/content-scoped",
        "base-anchored",
        "check_baseline_ratchet.py",
        "maintainer single-pr override",
        "red-to-green",
    ),
    "skill-authoring": (
        "sibling formatting conventions",
        "justify why none is needed",
        "frontmatter descriptions complete",
        "linked issue or justification",
        "frontmatter completeness",
    ),
    "specification-hierarchy": (
        "components, interfaces, and constraints",
        "persistent-state verification",
        "cross-document coverage",
        "cross-document staleness",
        "adr immutability",
        "accepted-risk",
        "check_adr_amendments.py",
        "rollback and reversion",
        "mirror-parity",
        "check_protobotv2_mirror_parity.py",
    ),
    "upgrade-fullsend": ("lock.yaml", "dry-run", "--check", "branch-sync"),
}


# Characters that block a required-term match at its boundary: letters,
# digits, and underscores. Hyphens are deliberately excluded so a term
# prefixed with CLI-flag dashes ("--force-with-lease") still matches the
# bare table entry ("force-with-lease"); see the module docstring.
_BOUNDARY_CHARS = "a-z0-9_"


def _term_pattern(term: str) -> re.Pattern[str]:
    """Compile a case-insensitive whole-word pattern for required *term*.

    The term must not be preceded or followed by a letter, digit, or
    underscore, which rejects a required term matching inside an
    unrelated longer word (``ready`` inside ``already``). A trailing
    literal ``s`` is tolerated before the closing boundary check so a
    plural/inflected form in prose (``dry-runs`` for the required term
    ``dry-run``) still matches.
    """
    normalized_term = re.escape(" ".join(term.split()))
    return re.compile(
        rf"(?<![{_BOUNDARY_CHARS}]){normalized_term}s?(?![{_BOUNDARY_CHARS}])",
        re.IGNORECASE,
    )


# A markdown heading line, used to scope which numbered-list items count
# as governance rules. Captures the leading '#' run (its level) and the
# heading's text.
_HEADING_PATTERN = re.compile(r"^(#{1,6})\s+(.*)$", re.MULTILINE)

# A numbered rule list item's lead-in. Matches both this repository's
# bold-lead convention, e.g. "1. **Account for all components...**", and a
# plain numbered item with no bold lead, e.g. "1. Preserve the user's
# intended behavior." (``eliciting-requirements``'s Operating Rules).
# Numbered lists are not unique to rule lists (numbered steps use them
# too), so this is only counted within a section introduced by a heading
# whose text matches _RULES_HEADING_WORD below.
_NUMBERED_RULE_ITEM_PATTERN = re.compile(r"^\d+\.\s+(?:\*\*)?", re.MULTILINE)

# The word a heading's text must contain (case-insensitively, as a whole
# word) to introduce a governance-rule section, e.g. "## Rules for
# creating or modifying specification documents".
_RULES_HEADING_WORD = re.compile(r"\brules?\b", re.IGNORECASE)


def count_numbered_rule_items(body_text: str) -> int:
    """Return how many numbered rule items *body_text* declares.

    Scans *body_text* for a markdown heading whose text contains the word
    "rule" or "rules" (case-insensitively) -- the convention this
    repository's governed skills and ``AGENTS.md`` use to introduce a
    numbered list of rules, e.g. "## Rules for creating or modifying
    specification documents". Within each such heading's section (up to
    the next heading at the same or a shallower level, or end of text),
    counts numbered list items whether or not they use a bold lead (see
    ``_NUMBERED_RULE_ITEM_PATTERN``). Each item is counted at most once
    even if it falls within nested rules headings. A heading containing
    "rule"/"rules" with no numbered items below it (for example a
    bullet-only "Rules for the content" section) contributes zero. A
    numbered list under an unrelated heading (for example ``board-tidy``'s
    "## Step 1: ..." sections) is not counted, because only the heading
    text signals a governance-rule list, not the list's own numbered
    formatting.
    """
    headings = list(_HEADING_PATTERN.finditer(body_text))
    counted_offsets: set[int] = set()
    for index, heading in enumerate(headings):
        if _RULES_HEADING_WORD.search(heading.group(2)) is None:
            continue
        level = len(heading.group(1))
        section_start = heading.end()
        section_end = len(body_text)
        for later_heading in headings[index + 1 :]:
            if len(later_heading.group(1)) <= level:
                section_end = later_heading.start()
                break
        for match in _NUMBERED_RULE_ITEM_PATTERN.finditer(
            body_text, section_start, section_end
        ):
            counted_offsets.add(match.start())
    return len(counted_offsets)


def _check_rule_coverage(skill_name: str, body_text: str) -> list[str]:
    """Return a violation message when *body_text* out-declares its table entry.

    Compares the skill body's numbered-rule count (see
    ``count_numbered_rule_items``) against the number of terms
    ``REQUIRED_DESCRIPTION_TERMS`` declares for *skill_name*. A skill with
    no table entry is reported separately by the missing-entry check in
    ``check_skill_file``, so this returns no violation for that case.
    """
    required_terms = REQUIRED_DESCRIPTION_TERMS.get(skill_name)
    if required_terms is None:
        return []
    rule_item_count = count_numbered_rule_items(body_text)
    if rule_item_count > len(required_terms):
        message = (
            f"skill body declares {rule_item_count} numbered rule(s) under "
            'a heading matching "rule"/"rules" but REQUIRED_DESCRIPTION_TERMS '
            f"for {skill_name!r} has only {len(required_terms)} term(s); add "
            "a term for each rule so a future rule addition cannot silently "
            "drop out of frontmatter enforcement"
        )
        return [message]
    return []


def _relative_posix_path(path_str: str) -> str:
    """Return *path_str* as a posix path relative to ``REPO_ROOT`` if possible."""
    path = Path(path_str)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(REPO_ROOT)
        except ValueError:
            return Path(path_str).as_posix()
    return path.as_posix()


def _skill_name_for(rel_path: str) -> str | None:
    """Return the skill directory name *rel_path* names, or None."""
    matched = SKILL_FILE_PATTERN.match(rel_path)
    return matched.group("name") if matched else None


def check_skill_file(skill_name: str, text: str) -> list[str]:
    """Return frontmatter violation messages for one SKILL.md's *text*.

    *skill_name* is the skill's directory basename, used to verify the
    frontmatter ``name`` field and to look up its required description
    terms.
    """
    split = split_frontmatter(text)
    if split is None:
        return ["missing opening/closing '---' YAML frontmatter delimiters"]
    frontmatter_text, body_text = split
    try:
        data = yaml.safe_load(frontmatter_text)
    except yaml.YAMLError as error:
        return [f"malformed YAML frontmatter: {error}"]
    if not isinstance(data, dict):
        return ["frontmatter must be a YAML mapping of 'name' and 'description'"]

    errors: list[str] = []

    disallowed = sorted(str(key) for key in data if key not in ALLOWED_FRONTMATTER_KEYS)
    if disallowed:
        errors.append(
            "disallowed harness-specific frontmatter field(s) "
            f"{disallowed}; only 'name' and 'description' are allowed "
            "(Adapter Contract)"
        )

    name_value = data.get("name")
    if name_value is None:
        errors.append("missing required 'name' field")
    elif not isinstance(name_value, str) or name_value != skill_name:
        errors.append(
            f"'name' field {name_value!r} does not match skill directory {skill_name!r}"
        )

    description_value = data.get("description")
    if description_value is None:
        errors.append("missing required 'description' field")
    elif not isinstance(description_value, str) or not description_value.strip():
        errors.append("'description' field must be a non-empty string")
    else:
        required_terms = REQUIRED_DESCRIPTION_TERMS.get(skill_name)
        if required_terms is None:
            errors.append(
                "no declared REQUIRED_DESCRIPTION_TERMS entry for skill "
                f"{skill_name!r}; add one in scripts/check_skill_frontmatter.py "
                "(see its module docstring)"
            )
        else:
            normalized_description = " ".join(description_value.split())
            missing = [
                term
                for term in required_terms
                if _term_pattern(term).search(normalized_description) is None
            ]
            if missing:
                errors.append(
                    "description omits required operation term(s) "
                    f"{missing} declared in REQUIRED_DESCRIPTION_TERMS for "
                    f"skill {skill_name!r}"
                )

    errors.extend(_check_rule_coverage(skill_name, body_text))
    return errors


def discover_skill_files(files: list[str] | None) -> list[Path]:
    """Return the SKILL.md paths to check.

    With explicit *files*, only entries matching ``SKILL_FILE_PATTERN`` are
    kept; everything else (a non-skill file passed by a caller invoking
    every check script uniformly) is silently ignored. With no files,
    every ``.agents/skills/*/SKILL.md`` in the repository is checked.
    """
    if files:
        return [
            f
            for f in (Path(entry) for entry in files)
            if _skill_name_for(_relative_posix_path(str(f)))
        ]
    return sorted((REPO_ROOT / ".agents" / "skills").glob("*/SKILL.md"))


def check(files: list[str] | None) -> int:
    """Return 0 when every targeted SKILL.md's frontmatter is compliant."""
    targets = discover_skill_files(files)
    if not targets:
        print("No .agents/skills/*/SKILL.md files to check.")
        return 0

    violations: dict[str, list[str]] = {}
    for path in targets:
        rel_path = _relative_posix_path(str(path))
        skill_name = _skill_name_for(rel_path)
        if skill_name is None:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            violations[rel_path] = [
                f"cannot read file ({type(error).__name__}: {error})"
            ]
            continue
        errors = check_skill_file(skill_name, text)
        if errors:
            violations[rel_path] = errors

    if not violations:
        print(f"{len(targets)} skill frontmatter file(s) OK.")
        return 0
    for rel_path in sorted(violations):
        for message in violations[rel_path]:
            print(f"ERROR: {rel_path}: {message}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check skill frontmatter descriptions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help=(
            "SKILL.md files to check (paths relative to the repository "
            "root); non-matching paths are ignored. With no arguments, "
            "every .agents/skills/*/SKILL.md file is checked."
        ),
    )
    args = parser.parse_args(argv)
    return check(args.files if args.files else None)


if __name__ == "__main__":
    sys.exit(main())
