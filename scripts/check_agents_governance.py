#!/usr/bin/env python3
"""Fail if a declared governance invariant phrase drops from its source file.

Used as the ``agents-governance`` local pre-commit hook (and via
``scripts/lint.py``). Each declared phrase names the repo-relative
file it must appear in (``source``, defaulting to ``AGENTS.md``); issue
#840 moved the specification-document hierarchy listing and rules out
of ``AGENTS.md`` into
``.agents/skills/specification-hierarchy/SKILL.md`` to relieve
chronic context-budget ceiling thrashing, and the four governance
phrases that moved with that text now declare
``.agents/skills/specification-hierarchy/SKILL.md`` as their
``source`` so this check keeps verifying them in their new home
instead of in ``AGENTS.md``. Issue #389 moved the Agent skills
authoring rules out of ``AGENTS.md`` into
``.agents/skills/skill-authoring/SKILL.md`` for the same reason, and
the grammatical-referent phrase below now declares that file as its
``source``, leaving ``AGENTS.md`` with zero declared phrases until
issue #1167 (below). Issue #761 is a regression of issue #545: a
context-budget prose consolidation under ``AGENTS.md``'s token ceiling
dropped four governance clauses (an ADR-immutability word, an
exhaustive-search qualifier, a deployment-topology word, and a
grammatical referent) while satisfying every existing check, because
``scripts/check_baseline_ratchet.py`` and ``skillsaw`` enforce only a
token count, not the wording inside it. Issue #1167 is the same
regression recurring in ``AGENTS.md`` itself: with zero phrases left
guarding it, a context-budget consolidation in PR #1165 dropped the
``GitHub`` closing-keyword qualifier and the worktree sentence's
grammatical subject and referent undetected, so this check now
declares invariant phrases sourced from ``AGENTS.md`` again. This script
adds the missing deterministic layer: a declared tuple of short
invariant phrases that must stay verbatim (after Markdown rewrap and
inline-code-backtick normalization) in their declared ``source``
file.

``GOVERNANCE_PHRASES`` is declared data, not a frozen specification. A
PR that deliberately changes the wording of a rule updates the
matching table entry in the same PR; the table does not freeze
V1-only text such as "first local Drafting Table" against an
authorized future rewrite (see the ``AGENTS.md`` Context Budget
Rule 3 discussion in issue #761's triage).

A phrase's ``source`` is the only file it is checked against; a phrase
missing from every other file (including ``AGENTS.md``, when ``source``
names a different file) is not itself a violation. A phrase may also
declare a ``diagnostic_source``: a repository script
whose string literals must independently contain the same phrase. This
guards diagnostic parity in both directions -- the phrase disappearing
from its declared ``source`` file, or the named script's diagnostic
message drifting away from the wording that ``source`` file promises.
The source is parsed
with the ``ast`` module instead of a line-based search, because an
implicitly concatenated string literal (an f-string followed by a
plain string, as in ``check_adr_amendments.py``'s mutation diagnostic)
is one AST node whose text can span two source lines; a single-line
``grep`` misses it (issue #761, confirmed in triage).

This check reads only working-tree file contents. Per ADR-0005
(``docs/decisions/0005-commit-hook-framework.md``), the gate
configuration holds only hooks that run with no VCS access, so this
script takes no git ref and inspects no diff; it is a presence check
against each phrase's declared ``source`` file as it stands.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_MD_RELATIVE = Path("AGENTS.md")
SPEC_HIERARCHY_SKILL_RELATIVE = Path(".agents/skills/specification-hierarchy/SKILL.md")
SKILL_AUTHORING_SKILL_RELATIVE = Path(".agents/skills/skill-authoring/SKILL.md")


@dataclass(frozen=True)
class GovernancePhrase:
    """One governance phrase a consolidation must not drop.

    ``phrase`` is matched after ``_normalize`` collapses Markdown line
    wraps and strips inline-code backticks, so a deliberate rewrap or
    added backtick is not itself a violation -- only the wording loss
    is. ``diagnostic_source``, when set, is a path relative to the
    repository root whose string literals must also contain ``phrase``
    verbatim (no normalization): the exact Python string the script
    emits, not a paraphrase of it.
    """

    phrase: str
    rationale: str
    source: Path = AGENTS_MD_RELATIVE
    diagnostic_source: Path | None = None


# Declared governance invariant phrases (issue #761). Keep this table
# as plain data: an intentional rule change in a phrase's declared
# source updates the matching entry's `phrase` in the same PR instead
# of treating the table as a permanent freeze. If adding an entry with a
# `diagnostic_source`, also update the `agents-governance` hook's
# `files` regex in `.pre-commit-config.yaml` (enforced by
# `test_check_agents_governance.py`).
GOVERNANCE_PHRASES: tuple[GovernancePhrase, ...] = (
    GovernancePhrase(
        phrase="rewritten or replaced in place",
        rationale=(
            "ADR immutability (specification-hierarchy skill, "
            "'Preserve accepted and superseded architecture decision "
            "records'); must match "
            "scripts/check_adr_amendments.py's mutation diagnostic"
        ),
        source=SPEC_HIERARCHY_SKILL_RELATIVE,
        diagnostic_source=Path("scripts") / "check_adr_amendments.py",
    ),
    GovernancePhrase(
        phrase="search every other governed docs/ document",
        rationale=(
            "Exhaustive cross-document staleness search "
            "(specification-hierarchy skill, 'Review agents must "
            "check for staleness introduced elsewhere')"
        ),
        source=SPEC_HIERARCHY_SKILL_RELATIVE,
    ),
    GovernancePhrase(
        phrase="first local Drafting Table",
        rationale=(
            "Drafting Table UX deployment-topology contract "
            "(specification-hierarchy skill)"
        ),
        source=SPEC_HIERARCHY_SKILL_RELATIVE,
    ),
    GovernancePhrase(
        phrase="verify the PR meets Rule 2's issue-or-justification requirement",
        rationale=(
            "Grammatical referent for the skill-file review rule "
            "(skill-authoring skill, 'Review agents must check for a "
            "linked issue or justification')"
        ),
        source=SKILL_AUTHORING_SKILL_RELATIVE,
    ),
    GovernancePhrase(
        phrase="declared-term check",
        rationale=(
            "Sibling terminology consistency between skill-authoring Rule 3 "
            "and the module docstring of scripts/check_skill_frontmatter.py"
        ),
        source=SKILL_AUTHORING_SKILL_RELATIVE,
    ),
    GovernancePhrase(
        phrase="Accepted risks require authorization",
        rationale=(
            "ADR accepted-risk governance (specification-hierarchy "
            "skill, 'Accepted risks require authorization; "
            "verification tables state executed methods only')"
        ),
        source=SPEC_HIERARCHY_SKILL_RELATIVE,
    ),
    GovernancePhrase(
        phrase="executed methods only",
        rationale=(
            "Verification table accuracy (specification-hierarchy "
            "skill, 'Accepted risks require authorization; "
            "verification tables state executed methods only')"
        ),
        source=SPEC_HIERARCHY_SKILL_RELATIVE,
    ),
    GovernancePhrase(
        phrase="GitHub closing keyword",
        rationale=(
            "Non-closing reference rule (AGENTS.md, 'Non-closing "
            "issue references and worktree conventions'); prevents "
            "lossy consolidation dropping the platform qualifier"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
    GovernancePhrase(
        phrase="Related to #<N> instead",
        rationale=(
            "Non-closing reference directive (AGENTS.md, 'Non-closing "
            "issue references and worktree conventions')"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
    GovernancePhrase(
        phrase="An isolated checkout for rebasing or review validation",
        rationale=(
            "Worktree checkout subject (AGENTS.md, 'Non-closing "
            "issue references and worktree conventions')"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
    GovernancePhrase(
        phrase="remove it when done",
        rationale=(
            "Worktree cleanup referent (AGENTS.md, 'Non-closing "
            "issue references and worktree conventions'); prevents "
            "dangling 'remove when done' referent loss"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
    GovernancePhrase(
        phrase="coverage unnoticed",
        rationale=(
            "EARS and specification integrity (AGENTS.md, 'EARS and "
            "specification integrity'); prevents lossy consolidation "
            "dropping the coverage-loss failure-mode qualifier"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
    GovernancePhrase(
        phrase="independent Fullsend reviewer",
        rationale=(
            "Reviewer role independence (AGENTS.md, 'EARS and "
            "specification integrity'); prevents lossy consolidation "
            "dropping the reviewer independence qualifier"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
    GovernancePhrase(
        phrase="list the CI configuration skipped in the PR body",
        rationale=(
            "Gate-only CI reporting destination (AGENTS.md, 'gate-reporting "
            "bullet under # AGENTS'); prevents lossy consolidation dropping "
            "where the skipped CI configuration must be recorded "
            "(issue #1241, PR #1211)"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
    GovernancePhrase(
        phrase="Do not claim gate or CI-configuration checks passed",
        rationale=(
            "Gate reporting fallback referents (AGENTS.md, 'gate-reporting "
            "bullet under # AGENTS'); prevents lossy consolidation dropping "
            "grammatical referents into 'claim neither passed' "
            "(PR #1211 finding f_5bf9f47292e76cbd)"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
    GovernancePhrase(
        phrase="retire the old record in the same specification PR",
        rationale=(
            "Requirement replacement retirement timing (AGENTS.md, 'EARS and "
            "specification integrity'); prevents lossy consolidation dropping "
            "the specification PR scope for record retirement"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
    GovernancePhrase(
        phrase="retag tests in the implementation PR that follows",
        rationale=(
            "Requirement replacement test retagging timing (AGENTS.md, 'EARS and "
            "specification integrity'); prevents lossy consolidation conflating "
            "test retags into the specification PR and violating the split gate "
            "(PR #1157, issue #411)"
        ),
        source=AGENTS_MD_RELATIVE,
    ),
)


class GovernanceCheckError(RuntimeError):
    """A governance invariant input cannot be read or parsed."""


def _normalize(text: str) -> str:
    """Collapse Markdown line wraps and inline-code backticks in *text*.

    Every run of whitespace -- including a wrapped continuation
    line's newline and leading indentation -- collapses to one space,
    and backticks are stripped, so a rewrap or an added/removed
    inline-code span around a word does not itself trigger a finding.
    """
    return re.sub(r"\s+", " ", text.replace("`", "")).strip()


def phrases_for_source(
    source: Path, phrases: tuple[GovernancePhrase, ...] = GOVERNANCE_PHRASES
) -> tuple[GovernancePhrase, ...]:
    """Return the declared *phrases* whose ``source`` is *source*."""
    return tuple(
        governance_phrase
        for governance_phrase in phrases
        if governance_phrase.source == source
    )


def missing_phrases_in_text(
    text: str, phrases: tuple[GovernancePhrase, ...]
) -> list[GovernancePhrase]:
    """Return the declared *phrases* absent from *text*."""
    normalized = _normalize(text)
    return [
        governance_phrase
        for governance_phrase in phrases
        if _normalize(governance_phrase.phrase) not in normalized
    ]


def missing_in_agents_md(agents_text: str) -> list[GovernancePhrase]:
    """Return the declared AGENTS.md-sourced phrases absent from *agents_text*.

    Only phrases whose declared ``source`` is ``AGENTS.md`` are checked; a
    phrase whose ``source`` names a different file (e.g. the
    specification-hierarchy skill) is never "missing" from AGENTS.md text
    because it was never declared to live there.
    """
    return missing_phrases_in_text(agents_text, phrases_for_source(AGENTS_MD_RELATIVE))


def _docstring_constant_ids(tree: ast.AST) -> set[int]:
    """Return the ``id()`` of every ``ast.Constant`` node that is a docstring.

    A docstring is the first statement of a ``Module``, ``ClassDef``,
    ``FunctionDef``, or ``AsyncFunctionDef`` body, when that statement
    is a bare string-literal expression. Matching by node identity
    (rather than by value) means a docstring's text that happens to
    recur as a plain literal elsewhere in the module -- e.g. a
    ``print`` call -- is not excluded by matching the docstring's
    text.
    """
    docstring_holders = (
        ast.Module,
        ast.ClassDef,
        ast.FunctionDef,
        ast.AsyncFunctionDef,
    )
    return {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, docstring_holders)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }


def _python_string_literals(path: Path) -> list[str]:
    """Return every static, non-docstring string literal in *path*.

    Uses the AST instead of a line-based search: Python merges
    adjacent string literals -- including an f-string followed by a
    plain literal -- into a single ``Constant`` node, and that merged
    text can span source lines. A single-line text search would miss
    a diagnostic phrase split across two source lines by that
    implicit concatenation.

    Module, class, and function/async-function docstrings are
    excluded (issue #804 N3): a docstring that merely mentions a
    governance phrase -- in prose describing what a diagnostic used to
    say, for example -- must not satisfy diagnostic parity for a
    phrase the script no longer actually emits in a print or raise
    statement.
    """
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GovernanceCheckError(
            f"cannot read {path} ({type(exc).__name__}: {exc})"
        ) from exc
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        raise GovernanceCheckError(f"cannot parse {path}: {exc}") from exc
    docstring_ids = _docstring_constant_ids(tree)
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstring_ids
    ]


def diagnostic_drift_errors(
    repo_root: Path,
    phrases: tuple[GovernancePhrase, ...] = GOVERNANCE_PHRASES,
) -> list[str]:
    """Return one diagnostic for each phrase whose source no longer emits it."""
    errors: list[str] = []
    literals_by_source: dict[Path, list[str] | GovernanceCheckError] = {}
    for governance_phrase in phrases:
        relative_source = governance_phrase.diagnostic_source
        if relative_source is None:
            continue
        source_path = repo_root / relative_source
        if source_path not in literals_by_source:
            try:
                literals_by_source[source_path] = _python_string_literals(source_path)
            except GovernanceCheckError as exc:
                literals_by_source[source_path] = exc
        cached = literals_by_source[source_path]
        if isinstance(cached, GovernanceCheckError):
            errors.append(f"ERROR: {cached}")
            continue
        if not any(governance_phrase.phrase in literal for literal in cached):
            errors.append(
                "ERROR: diagnostic parity: "
                f"{relative_source.as_posix()} no longer emits a string "
                f'literal containing "{governance_phrase.phrase}"; update '
                "GOVERNANCE_PHRASES in scripts/check_agents_governance.py "
                f"and {governance_phrase.source.as_posix()} together"
            )
    return errors


def missing_phrase_errors(
    repo_root: Path,
    phrases: tuple[GovernancePhrase, ...] = GOVERNANCE_PHRASES,
) -> list[str]:
    """Return one diagnostic for each declared phrase missing from its source."""
    sources: list[Path] = []
    for governance_phrase in phrases:
        if governance_phrase.source not in sources:
            sources.append(governance_phrase.source)

    errors: list[str] = []
    for source in sources:
        source_path = repo_root / source
        source_rel = source.as_posix()
        try:
            source_text = source_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(
                f"ERROR: cannot read {source_path} ({type(exc).__name__}: {exc})"
            )
            continue
        for governance_phrase in missing_phrases_in_text(
            source_text, phrases_for_source(source, phrases=phrases)
        ):
            errors.append(
                "ERROR: governance invariant phrase missing: "
                f'"{governance_phrase.phrase}" ({governance_phrase.rationale}) is '
                f"no longer present in {source_rel}"
            )
    return errors


def check(repo_root: Path = REPO_ROOT) -> int:
    """Return 0 when every governance source file retains its declared phrases."""
    errors = missing_phrase_errors(repo_root)
    errors.extend(diagnostic_drift_errors(repo_root))

    if errors:
        for line in errors:
            print(line, file=sys.stderr)
        return 1

    sources_rel = sorted(
        {
            governance_phrase.source.as_posix()
            for governance_phrase in GOVERNANCE_PHRASES
        }
    )
    print(
        f"Validated {len(GOVERNANCE_PHRASES)} governance invariant phrase(s) "
        f"across {len(sources_rel)} file(s): {', '.join(sources_rel)}."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check the declared governance invariants."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help=(
            "positional file arguments are accepted and ignored for CLI "
            "compatibility with sibling check scripts"
        ),
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="repository root (default: parent of scripts/)",
    )
    args = parser.parse_args(argv)
    return check(repo_root=args.repo_root)


if __name__ == "__main__":
    sys.exit(main())
