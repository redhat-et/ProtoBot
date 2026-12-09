#!/usr/bin/env python3
"""Fail if a Markdown prose line exceeds 80 characters (MD013).

Used as the ``check-markdown-line-length`` local pre-commit hook.
``.github/markdownlint-cli2.yaml`` configures markdownlint's
``MD013/line-length`` rule with ``code_blocks: false``, ``tables: false``,
and ``stern: true``; it does not set ``line_length``, so markdownlint's
default of 80 columns applies. This check mirrors those settings:

- The 80-column limit is fixed. This check hard-codes markdownlint's
  default rather than reading ``.github/markdownlint-cli2.yaml``; if the
  configuration ever sets ``MD013``'s ``line_length``, this check will not
  follow it.
- With ``stern: true``, markdownlint reports a long line that contains
  spaces (it could be rewrapped) and allows a long line only when the
  line satisfies its ``notWrappableRe`` (``^(?:[#>\\s]*\\s)?\\S*$``): only
  ``#``, ``>``, and whitespace may precede the final run of
  non-whitespace. This check mirrors that with the unbreakable-token
  exception: a line whose content has no internal whitespace is not
  reported. A list marker before a single long token does not qualify.
- ``code_blocks: false`` excludes fenced code blocks (via
  ``scripts/markdown_fence.py``'s ``fenced_code_mask``, shared with
  ``scripts/check_adr_amendments.py``,
  ``scripts/check_validator_spec_parity.py``, and
  ``scripts/check_markdown_atx_headings.py``) and indented code blocks
  (four leading spaces or a tab) that do not interrupt a paragraph.
- ``tables: false`` excludes the rows of a GFM pipe table: a header
  row, a delimiter row with the same number of cells, and the body
  rows that follow until a blank line or the start of another
  block-level element. A lone ``| ... |`` line that is not part of a
  real table is not exempt.
- A leading YAML frontmatter block (``scripts/frontmatter.py``'s
  ``split_frontmatter``) is excluded entirely, matching
  markdownlint's default frontmatter handling (it is YAML, not Markdown
  prose) -- without this, a long ``description:`` frontmatter value such
  as ``.opencode/agents/drafting-table.md``'s would be a false positive.
- markdownlint's MD013 always exempts a line consisting solely of a
  CommonMark link reference definition (``[label]: destination`` with an
  optional title and nothing else) and a stand-alone line consisting
  solely of a Markdown link, image, autolink, or GFM literal autolink
  (a bare ``https?://`` or ``www.`` URL), optionally emphasis-wrapped
  (``**[text](url)**``), because neither can be split across lines.
  This check mirrors that: see ``_LINK_REFERENCE_DEFINITION`` and
  ``_SOLE_LINK_LINE`` below. The
  link reference definition must be a complete single-line definition:
  an opening bracket pair, a colon, a destination (angle-bracketed or
  non-whitespace), an optional title, and nothing else. A line such as
  ``[label]: this is not a url ...`` is not a reference definition and
  is reported.
- markdownlint's inline configuration comments are honored for MD013:
  ``<!-- markdownlint-disable [rules] -->`` / ``-enable [rules]``
  (a stateful toggle, in effect starting with directives on the line
  that carries them) and ``-disable-line [rules]`` /
  ``-disable-next-line [rules]`` (a one-line override that always
  masks the target line, independent of the toggle state and not
  reversible by another directive on the same line). A directive with
  no rule names, or one listing ``MD013`` or its ``line-length``
  alias (case-insensitive), targets this check; a directive naming
  only other rules (for example ``MD018``) does not. See
  ``_INLINE_DIRECTIVE`` and ``_directive_mask`` below, which mirror
  markdownlint's ``inlineCommentStartRe`` and per-line state tracking
  (issue #949).

Known differences from markdownlint (documented limits, not an attempt
to reproduce the full rule):

- ``strict: true`` is not supported: markdownlint would then flag long
  unbreakable lines too; this check never does.
- Link reference definitions are validated only as a single line, and
  without escape handling. A multi-line reference definition over 80
  characters is reported here although markdownlint exempts it.
- Indented code blocks are detected approximately: an indented line is
  not code when it directly follows a paragraph line (paragraph lines
  are tracked approximately; lazy continuation inside container blocks,
  setext headings, and HTML blocks may differ from micromark).
- Table detection supports GFM pipe tables with optional leading and
  trailing pipes. Escaped pipes in the header or delimiter row are not
  handled. The table ends at a blank line or at an ATX heading, fenced
  code block, thematic break, list marker, or blockquote marker; HTML
  blocks, math blocks, and container blocks are not modeled.
- HTML blocks and math blocks are not masked by markdownlint's MD013
  either (verified against markdownlint-cli2), so this check flags
  over-length lines in them as well.
- Only ``disable``, ``enable``, ``disable-line``, and
  ``disable-next-line`` directives are recognized. markdownlint's
  ``capture``/``restore``, ``disable-file``/``enable-file``, and
  ``configure-file`` actions are not supported; a comment using one of
  them is inert here.
- A directive must open and close (``<!--`` ... ``-->``) on the same
  line, matching markdownlint's own single-line comment scan; a
  comment split across lines is not recognized by either side.
- A directive is recognized as plain text, independent of fenced code
  blocks, tables, or frontmatter -- matching markdownlint, which scans
  raw lines rather than the parsed document tree.

The fixture corpus in ``tests/fixtures/markdownlint_parity/`` and
``scripts/test_markdown_gate_parity.py`` (issue #884) pin the shapes
where this check and markdownlint agree, checked against a live
markdownlint-cli2 in CI; the corpus deliberately excludes the
container-block continuation case above.

This check does not implement the rest of markdownlint's MD013 options
(``heading_line_length``, ``code_block_line_length``, ``headings``) or
any other rule. It exists so a sandboxed coding agent hard-wrapping
prose to 80 characters has a deterministic offline check before pushing:
``markdownlint-cli2`` itself lives in ``.github/pre-commit-ci.yaml``
(not the offline gate, ``.pre-commit-config.yaml``) because it needs
Node.js and a remote git clone that cannot run in a network-isolated
sandbox. This recurred on PR #790 (``.fullsend/README.md`` lines 220 and
250, five consecutive CI failures over two hours; see issue #819).

Under ADR-0005 (``docs/decisions/0005-commit-hook-framework.md``), the
check imports ``scripts/markdown_scan.py``'s ``find_repo_markdown_files``
and ``relative_posix_path``, ``scripts/markdown_fence.py``'s
``fenced_code_mask``, and ``scripts/frontmatter.py``'s
``split_frontmatter`` inside function bodies rather than at module scope,
mirroring ``scripts/check_markdown_atx_headings.py``'s
``find_violations``; ``scripts/check_gate_invariant.py``'s
``HELPER_CONSUMERS`` declares this module a consumer of all three shared
helpers.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# markdownlint's default MD013 line-length limit (its ``line_length``
# parameter), also the effective limit of .github/markdownlint-cli2.yaml,
# which does not override the default.
_LINE_LENGTH_LIMIT = 80

# An escaped pipe does not act as a cell separator in a GFM table row.
_TABLE_PIPE_ESCAPE = re.compile(r"(?<!\\)\|")

# One cell of a table delimiter row: hyphens with optional leading and
# trailing alignment colons.
_TABLE_DELIMITER_CELL = re.compile(r"^:?-{1,}:?$")

# A line that cannot be part of a table body: it starts another
# block-level element and therefore closes the table.
_ATX_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_THEMATIC_BREAK = re.compile(
    r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$"
)
_LIST_MARKER = re.compile(r"^ {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]")
_BLOCKQUOTE_MARKER = re.compile(r"^ {0,3}>")

# A line indented by four spaces or a tab: an indented code block line.
_INDENTED_CODE_LINE = re.compile(r"^(?: {4}|\t)")

# A CommonMark link reference definition on a single line: up to three
# leading spaces, a bracketed label, ':', a destination (angle-bracketed
# or a run of non-whitespace, non-bracket characters), an optional title,
# and nothing else. A line such as ``[label]: this is not a url ...``
# fails to match because the trailing words are not a title.
_LINK_REFERENCE_DEFINITION = re.compile(
    r"^ {0,3}\[[^\[\]\n]+\]:[ \t]*"
    r"(?:<[^\n<>]*>|[^\s\[\]()\\]+)"
    r"(?:[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^)\n]*\)))?"
    r"[ \t]*$"
)

# A line consisting solely of a Markdown link/image (inline syntax), an
# autolink, or a GFM literal autolink (a bare ``https?://`` or ``www.`` URL),
# optionally prefixed by a single list marker or blockquote marker and its
# following whitespace, or optionally wrapped in one pair of emphasis
# markers (``**[text](url)**``). Matches markdownlint's exception for a
# stand-alone line that is only a link: wrapping it would break the URL.
_SOLE_LINK_LINE = re.compile(
    r"^\s*(?:[-*+]\s+|\d+[.)]\s+|>\s*)?"
    r"(?:!?\[[^\]]*\]\([^)]*\)|<\S+>|(?:https?://|www\.)\S+"
    r"|(\*\*|__|\*|_)!?\[[^\]]*\]\([^)]*\)\1)"
    r"\s*$"
)

# markdownlint's MD013 notWrappableRe (``^(?:[#>\s]*\s)?\S*$``): a line is
# unwrappable only when everything before its final run of non-whitespace is
# ``#``, ``>``, or whitespace. A list marker (``-``, ``*``, ``+``, ``1.``,
# ``1)``) does not qualify.
_NOT_WRAPPABLE = re.compile(r"^(?:[#>\s]*\s)?\S*$")

# A markdownlint inline configuration comment that opens and closes on one
# line. Mirrors markdownlint's ``inlineCommentStartRe`` plus its
# ``indexOf("-->", ...)`` parameter scan. All nine of markdownlint's
# actions are listed -- longer, more specific names first within each
# ``disable``/``enable`` prefix group, so e.g. ``disable-file`` is not
# mistaken for a bare ``disable`` with ``-file ...`` leaking into its
# parameter -- but ``_directive_mask`` below only acts on ``disable``,
# ``enable``, ``disable-line``, and ``disable-next-line`` (see the module
# docstring); a comment using one of the other five actions is matched
# (and so does not leak into a shorter action's parameter) but otherwise
# ignored. Matching is case-insensitive, like markdownlint's
# ``gi``-flagged regex.
_INLINE_DIRECTIVE = re.compile(
    r"<!--\s*markdownlint-(disable-next-line|disable-line|disable-file|enable-file"
    r"|disable|enable|capture|restore|configure-file)(?=\s|-->)(.*?)-->",
    re.IGNORECASE,
)

# The rule id and alias (markdownlint's ``names: ["MD013", "line-length"]``)
# that select this rule in a directive's rule-name list.
_MD013_DIRECTIVE_NAMES = frozenset({"MD013", "LINE-LENGTH"})

# Paths excluded from repository-wide Markdown scans, matching the
# ``exclude:`` pattern registered in ``.pre-commit-config.yaml``. The
# parity fixture corpus under ``tests/fixtures/markdownlint_parity/`` is
# intentionally non-compliant and is excluded here as well.
# ``.github/markdownlint-cli2.yaml`` does not ignore it; the parity
# oracle (``scripts/test_markdown_gate_parity.py``) must lint it.
_DEFAULT_EXCLUDE = re.compile(
    r"^(\.agents/|\.claude/|\.github/pull_request_template\.md|validator/vendor/|tests/fixtures/markdownlint_parity/)"
)


def _is_unbreakable_token(line: str) -> bool:
    """Return True when *line* matches markdownlint's notWrappableRe.

    Mirrors markdownlint's MD013 stern-mode exception for a long line
    that cannot be wrapped at any column, such as a bare long URL or
    anchor reference. Only ``#``, ``>``, and whitespace may precede the
    final run of non-whitespace, so a long token after a list marker
    (``- <token>``) is still reported, matching markdownlint.
    """
    return bool(_NOT_WRAPPABLE.match(line))


def _directive_targets_md013(parameter: str) -> bool:
    """Return True when a directive's rule-name *parameter* selects MD013.

    A blank parameter (a bare ``<!-- markdownlint-disable -->``) targets
    every rule, matching markdownlint's ``applyEnableDisable``, which
    expands an empty parameter to its full rule list. Otherwise the
    parameter is a whitespace-separated list of rule ids or aliases,
    matched case-insensitively against ``_MD013_DIRECTIVE_NAMES``.
    """
    trimmed = parameter.strip()
    if not trimmed:
        return True
    return any(name.upper() in _MD013_DIRECTIVE_NAMES for name in trimmed.split())


def _directive_mask(lines: list[str]) -> list[bool]:
    """Return a per-line mask that is True where MD013 is masked for *lines*.

    ``disable``/``enable`` form a stateful toggle (MD013 starts enabled,
    matching ``.github/markdownlint-cli2.yaml``'s ``default: true``): a
    directive updates the toggle before the mask for its own line is
    recorded, so a line that both carries a ``disable`` comment and
    over-length prose is itself masked, and a line that re-``enable``s
    MD013 is itself evaluated under the new state. This mirrors
    markdownlint updating its per-line state immediately after scanning
    each line's own directives.

    ``disable-line`` and ``disable-next-line`` are a separate, one-way
    overlay: they only ever mask a line, applied after the toggle mask is
    computed, so they cannot be reversed by an ``enable`` directive on the
    same line (matching markdownlint, which applies them as a later pass
    over the already-computed per-line state).
    """
    mask = [False] * len(lines)
    disabled = False
    total = len(lines)
    for index, line in enumerate(lines):
        for match in _INLINE_DIRECTIVE.finditer(line):
            action = match.group(1).lower()
            if not _directive_targets_md013(match.group(2)):
                continue
            if action == "disable":
                disabled = True
            elif action == "enable":
                disabled = False
            elif action == "disable-line":
                mask[index] = True
            elif action == "disable-next-line" and index + 1 < total:
                mask[index + 1] = True
        mask[index] = mask[index] or disabled
    return mask


def _split_table_row(line: str) -> list[str] | None:
    """Split a GFM pipe-table row into stripped cell contents.

    Handles optional leading and trailing pipes and backslash-escaped
    pipes (``\\|`` does not act as a separator). Returns ``None`` for a
    blank line. The returned cells carry no surrounding whitespace.
    """
    match = re.match(r"^ {0,3}(.*)$", line)
    if match is None:  # unreachable: the pattern matches everything
        return None
    row = match.group(1).rstrip()
    if not row:
        return None
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    row = row.removeprefix("|")
    return [cell.strip() for cell in _TABLE_PIPE_ESCAPE.split(row)]


def _is_block_start(line: str) -> bool:
    """Return True when *line* starts another block-level element."""
    return bool(
        _ATX_HEADING.match(line)
        or _THEMATIC_BREAK.match(line)
        or _LIST_MARKER.match(line)
        or _BLOCKQUOTE_MARKER.match(line)
    )


def _table_line_mask(lines: list[str], fenced: list[bool]) -> list[bool]:
    """Return a per-line mask that is True for lines of GFM pipe tables.

    A table starts at a header row immediately followed by a delimiter
    row (hyphen cells with optional alignment colons, at least one pipe,
    and the same cell count as the header). Its body runs until a blank
    line or the start of another block-level element.
    """
    mask = [False] * len(lines)
    index = 0
    total = len(lines)
    while index < total:
        if fenced[index] or not lines[index].strip():
            index += 1
            continue
        if index + 1 < total and not fenced[index + 1]:
            header = _split_table_row(lines[index])
            delimiter = _split_table_row(lines[index + 1])
            delimiter_is_delimiter = (
                delimiter is not None
                and _TABLE_PIPE_ESCAPE.search(lines[index + 1]) is not None
                and all(_TABLE_DELIMITER_CELL.match(cell) for cell in delimiter)
            )
            if (
                header is not None
                and delimiter_is_delimiter
                and len(header) == len(delimiter)
            ):
                mask[index] = True
                mask[index + 1] = True
                body = index + 2
                while (
                    body < total
                    and lines[body].strip()
                    and not fenced[body]
                    and not _is_block_start(lines[body])
                ):
                    mask[body] = True
                    body += 1
                index = body
                continue
        index += 1
    return mask


def _is_paragraph_line(line: str) -> bool:
    """Return True when *line* is a paragraph-content line.

    A paragraph line prevents an indented line that follows it from
    opening an indented code block (CommonMark: indented code cannot
    interrupt a paragraph). ATX headings and thematic breaks are not
    paragraph lines; every other non-blank line is treated as one.
    """
    return not (_ATX_HEADING.match(line) or _THEMATIC_BREAK.match(line))


def _indented_code_mask(
    lines: list[str], fenced: list[bool], table_lines: list[bool]
) -> list[bool]:
    """Return a per-line mask that is True for indented code block lines.

    An indented line (four leading spaces or a tab) opens an indented
    code block only when the preceding line does not continue a
    paragraph (CommonMark's "no interrupting a paragraph" rule); an
    indented code block then runs until a line that is not indented.
    Table lines and fenced lines are not paragraph lines.
    """
    mask = [False] * len(lines)
    prev_paragraph = False
    for index, line in enumerate(lines):
        if fenced[index] or table_lines[index]:
            mask[index] = False
            prev_paragraph = False
            continue
        if not line.strip():
            # A blank line inside an indented code block is part of the
            # block; it is never over the limit, so masking it is not
            # required either way.
            mask[index] = False
            prev_paragraph = False
            continue
        if _INDENTED_CODE_LINE.match(line) and not prev_paragraph:
            mask[index] = True
        else:
            mask[index] = False
        prev_paragraph = _is_paragraph_line(line)
    return mask


def find_violations(text: str) -> list[tuple[int, str]]:
    """Return ``(line_number, line_text)`` for each MD013-triggering line.

    A YAML frontmatter block at the top of *text* is excluded entirely.
    Lines inside a fenced code block, indented code block, GFM pipe
    table, link reference definition, sole-link line, and unbreakable
    single-token line are also excluded. A line masked by a
    markdownlint inline configuration directive (see ``_directive_mask``)
    is excluded too, evaluated over the same raw lines as everything
    else -- a directive inside a fenced code block still takes effect,
    matching markdownlint's own raw-line directive scan.

    The ``markdown_fence`` and ``frontmatter`` imports are deferred to
    this function body (rather than module scope). They resolve to
    repository files (``scripts/markdown_fence.py`` and
    ``scripts/frontmatter.py``), not third-party packages. Since the
    December 2026 (#854) amendment, ``scripts/check_gate_invariant.py``'s
    import scan inspects imports at every nesting depth, function bodies
    included, of a file reached through another module's import chain,
    so the deferral no longer hides anything from the scan; the
    ``HELPER_CONSUMERS`` entries keep the test-hook trigger rule
    precise (mirrors
    ``scripts/check_markdown_atx_headings.py``'s
    ``find_violations``). The ``check`` body defers its
    ``markdown_scan`` import for the same reason.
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
    table_lines = _table_line_mask(lines, fenced)
    indented = _indented_code_mask(lines, fenced, table_lines)
    directive_disabled = _directive_mask(lines)
    violations: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if len(line.rstrip("\r\n")) <= _LINE_LENGTH_LIMIT:
            continue
        if fenced[index]:
            continue
        if table_lines[index]:
            continue
        if indented[index]:
            continue
        if directive_disabled[index]:
            continue
        if _LINK_REFERENCE_DEFINITION.match(line):
            continue
        if _SOLE_LINK_LINE.match(line):
            continue
        if _is_unbreakable_token(line):
            continue
        violations.append((line_offset + index + 1, line))
    return violations


def check(files: list[str] | None) -> int:
    """Return 0 when none of *files* contain an MD013-triggering line.

    With no *files*, every ``.md`` file in the repository (excluding
    paths matched by ``_DEFAULT_EXCLUDE``) is checked.
    """
    try:
        from markdown_scan import find_repo_markdown_files, relative_posix_path
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.markdown_scan import (
            find_repo_markdown_files,
            relative_posix_path,
        )

    if files:
        targets = [Path(entry) for entry in files if entry.endswith(".md")]
    else:
        targets = [
            path
            for path in find_repo_markdown_files(REPO_ROOT)
            if not _DEFAULT_EXCLUDE.search(relative_posix_path(str(path), REPO_ROOT))
        ]

    if not targets:
        print("No Markdown files to check.")
        return 0

    had_violation = False
    for path in targets:
        rel_path = relative_posix_path(str(path), REPO_ROOT)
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
