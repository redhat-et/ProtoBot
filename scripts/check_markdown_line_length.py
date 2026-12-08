#!/usr/bin/env python3
"""Fail if a Markdown prose line exceeds 80 characters (MD013).

Used as the ``check-markdown-line-length`` local pre-commit hook.
``.github/markdownlint-cli2.yaml`` configures markdownlint's
``MD013/line-length`` rule with ``code_blocks: false`` and
``tables: false`` (the repository's default 80-character limit still
applies to prose). Under ADR-0005
(``docs/decisions/0005-commit-hook-framework.md``), ``markdownlint-cli2``
itself lives in ``.github/pre-commit-ci.yaml`` (not the offline gate,
``.pre-commit-config.yaml``) because it needs Node.js and a remote git
clone that cannot run in a network-isolated sandbox. That left the
offline gate with no Markdown line-length validation, so a sandboxed
coding agent hard-wrapping prose to 80 characters had no deterministic
way to catch a line landing at 81 characters before pushing:
``pre-commit run --files`` passed cleanly (the hook that would have
caught it is CI-only) and ``scripts/lint.py --files`` failed on the same
hook's network clone instead of reporting the real defect. This
recurred on PR #790 (``.fullsend/README.md`` lines 220 and 250, five
consecutive CI failures over two hours; see issue #819). This check
closes that gap with a standard-library-only, offline equivalent for
exactly this failure mode.

Fenced code blocks (both ```` ``` ```` and ``~~~``) are masked via
``scripts/markdown_fence.py``'s ``fenced_code_mask``, shared with
``scripts/check_adr_amendments.py``,
``scripts/check_validator_spec_parity.py``, and
``scripts/check_markdown_atx_headings.py``, matching
``code_blocks: false``. A YAML frontmatter block at the top of a file
(``scripts/frontmatter.py``'s ``split_frontmatter``, shared with
``scripts/check_skill_frontmatter.py``) is excluded entirely, matching
markdownlint's default frontmatter handling (it is YAML, not Markdown
prose) -- without this, a long ``description:`` frontmatter value such
as ``.opencode/agents/drafting-table.md``'s would be a false positive.
A table row (a line matching ``^ *\\|.*\\| *$``) is excluded, matching
``tables: false``.

Beyond code blocks, tables, and frontmatter, markdownlint's MD013 does
not flag a line consisting solely of a CommonMark link reference
definition (``[label]: destination``) or a line consisting solely of a
Markdown link or autolink, because neither can be split across lines.
This check mirrors that: see ``_LINK_REFERENCE_DEFINITION`` and
``_SOLE_LINK_LINE`` below. It also mirrors markdownlint's long-standing
exception for a line that, once any leading indentation, list marker,
or blockquote marker is stripped, contains no internal whitespace (for
example a bare long URL): such a line cannot be wrapped at any column,
so flagging it would demand an impossible fix. Running this check with
no exclusions against every tracked Markdown file in this repository
(outside ``_DEFAULT_EXCLUDE``) surfaced exactly this set of patterns
(79 link reference definitions, 52 sole-link lines, 20 unbreakable
single-token lines, and 1 frontmatter value) as the only lines over 80
characters that are not already inside a fence or table; none of them
are flagged by markdownlint in CI today, confirming the exclusions
match markdownlint's actual behavior rather than widening this check's
tolerance beyond it.

This check does not implement the rest of markdownlint's MD013 options
(``heading_line_length``, ``strict``, ``stern``) or any other rule --
it only targets the line-length failure mode that has caused repeated
CI failures for coding agents.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# markdownlint's default MD013 line-length limit, also configured (by
# omission -- it is the default) in .github/markdownlint-cli2.yaml.
_LINE_LENGTH_LIMIT = 80

# A table row: optional leading spaces, a '|', arbitrary content, a
# closing '|', optional trailing spaces. Matches the GFM table style
# used throughout this repository's docs (every row opens and closes
# with '|'), mirroring markdownlint's 'tables: false' exclusion.
_TABLE_ROW = re.compile(r"^ *\|.*\| *$")

# A CommonMark link reference definition: up to three leading spaces
# (CommonMark's allowance), a bracketed label, ':', then the start of a
# destination. The rest of the line (destination and optional title) is
# not re-validated here -- only that the line opens like a reference
# definition, which is enough to match markdownlint's exception for it.
_LINK_REFERENCE_DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:\s*\S")

# A line consisting solely of a Markdown link/image (inline syntax) or
# an autolink, optionally prefixed by a single list marker or
# blockquote marker and its following whitespace. Matches markdownlint's
# exception for a line that is only a link: wrapping it would break the
# URL.
_SOLE_LINK_LINE = re.compile(
    r"^\s*(?:[-*+]\s+|\d+[.)]\s+|>\s*)?"
    r"(?:!?\[[^\]]*\]\([^)]*\)|<\S+>)\s*$"
)

# A leading list marker, numbered-list marker, or blockquote marker
# (repeated, for a nested list item), stripped before testing whether
# the remaining content has any internal whitespace.
_LEADING_MARKERS = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+|>\s*)*")

# Paths excluded from repository-wide Markdown scans, matching the
# ``exclude:`` pattern registered in ``.pre-commit-config.yaml`` and the
# ignores in ``.github/markdownlint-cli2.yaml``.
_DEFAULT_EXCLUDE = re.compile(
    r"^(\.agents/|\.claude/|\.github/pull_request_template\.md|validator/vendor/)"
)


def _is_unbreakable_token(line: str) -> bool:
    """Return True when *line*, stripped of markup, has no internal whitespace.

    Mirrors markdownlint's MD013 exception for a long line that cannot
    be wrapped at any column, such as a bare long URL or anchor
    reference, after stripping a leading list, numbered-list, or
    blockquote marker that would not itself be part of the unbreakable
    token.
    """
    stripped = line.strip()
    core = _LEADING_MARKERS.sub("", stripped)
    return " " not in core and "\t" not in core


def find_violations(text: str) -> list[tuple[int, str]]:
    """Return ``(line_number, line_text)`` for each MD013-triggering line.

    A YAML frontmatter block at the top of *text* is excluded entirely.
    Lines inside a fenced code block, table rows, link reference
    definitions, sole-link lines, and unbreakable single-token lines are
    also excluded.

    The ``markdown_fence`` and ``frontmatter`` imports are deferred to
    this function body (rather than module scope) so
    ``scripts/check_gate_invariant.py``'s import scan, which only
    inspects module-scope imports of a file reached through another
    module's import chain, does not need to resolve them when this
    module is loaded as ``scripts.<name>`` by a sibling test file
    (mirrors ``scripts/check_markdown_atx_headings.py``'s
    ``find_violations``).
    """
    try:
        from markdown_fence import fenced_code_mask
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.markdown_fence import fenced_code_mask

    try:
        from frontmatter import split_frontmatter
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.frontmatter import split_frontmatter

    split = split_frontmatter(text)
    body = split[1] if split is not None else text
    line_offset = text.count("\n", 0, len(text) - len(body)) if split is not None else 0

    lines = body.splitlines()
    fenced = fenced_code_mask(lines)
    violations: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if len(line.rstrip("\r\n")) <= _LINE_LENGTH_LIMIT:
            continue
        if fenced[index]:
            continue
        if _TABLE_ROW.match(line):
            continue
        if _LINK_REFERENCE_DEFINITION.match(line):
            continue
        if _SOLE_LINK_LINE.match(line):
            continue
        if _is_unbreakable_token(line):
            continue
        violations.append((line_offset + index + 1, line))
    return violations


def _relative_posix_path(path_str: str) -> str:
    """Return *path_str* as a posix path relative to ``REPO_ROOT`` if possible.

    Resolves both absolute and relative inputs against the current working
    directory and derives the path relative to ``REPO_ROOT``. If the path is
    outside ``REPO_ROOT`` (or fails to resolve), the posix representation of
    *path_str* is returned.
    """
    path = Path(path_str)
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except (ValueError, OSError, RuntimeError):
        return path.as_posix()


def _find_repo_markdown_files(root: Path) -> list[Path]:
    """Return sorted ``*.md`` files under *root*, guarding against symlink cycles.

    Traverses directories starting from *root*. Directory symlinks are not
    recursed into, and visited directory identities (via ``resolve()``) are
    tracked to guard against symlink loops, mirroring the guard in
    ``scripts/check_gate_invariant.py`` and
    ``scripts/check_markdown_atx_headings.py``.
    """
    md_files: list[Path] = []
    seen_dirs: set[Path] = set()
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            identity = current.resolve() if current.is_dir() else current
        except (OSError, RuntimeError):
            identity = current
        if identity in seen_dirs:
            continue
        seen_dirs.add(identity)
        try:
            for entry in current.iterdir():
                try:
                    if entry.is_dir():
                        if not entry.is_symlink():
                            stack.append(entry)
                    elif entry.is_file() and entry.name.endswith(".md"):
                        md_files.append(entry)
                except OSError:
                    continue
        except OSError:
            continue
    return sorted(md_files)


def check(files: list[str] | None) -> int:
    """Return 0 when none of *files* contain an MD013-triggering line.

    With no *files*, every ``.md`` file in the repository (excluding
    paths matched by ``_DEFAULT_EXCLUDE``) is checked.
    """
    if files:
        targets = [Path(entry) for entry in files if entry.endswith(".md")]
    else:
        targets = [
            path
            for path in _find_repo_markdown_files(REPO_ROOT)
            if not _DEFAULT_EXCLUDE.search(_relative_posix_path(str(path)))
        ]

    if not targets:
        print("No Markdown files to check.")
        return 0

    had_violation = False
    for path in targets:
        rel_path = _relative_posix_path(str(path))
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            print(f"ERROR: {rel_path}: cannot read file: {error}", file=sys.stderr)
            had_violation = True
            continue
        for line_number, line in find_violations(text):
            had_violation = True
            length = len(line.rstrip("\r\n"))
            print(
                f"{rel_path}:{line_number}: line length {length} exceeds "
                f"{_LINE_LENGTH_LIMIT} characters (MD013).",
                file=sys.stderr,
            )

    if had_violation:
        return 1
    print(f"{len(targets)} Markdown file(s) OK.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check Markdown files for over-length lines."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help=(
            "Markdown files to check (paths relative to the repository "
            "root); non-'.md' paths are ignored. With no arguments, every "
            "'.md' file in the repository (excluding vendored and agent "
            "paths ignored by .pre-commit-config.yaml) is checked."
        ),
    )
    args = parser.parse_args(argv)
    return check(args.files if args.files else None)


if __name__ == "__main__":
    sys.exit(main())
