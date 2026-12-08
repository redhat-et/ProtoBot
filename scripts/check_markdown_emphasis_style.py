#!/usr/bin/env python3
"""Fail if a Markdown line uses single-asterisk emphasis (MD049).

Used as the ``check-markdown-emphasis-style`` local pre-commit hook.
``.github/markdownlint-cli2.yaml`` configures markdownlint's
``MD049/emphasis-style`` rule with ``style: underscore``: a document
must write emphasis as ``_text_``, not ``*text*``. Under ADR-0005
(``docs/decisions/0005-commit-hook-framework.md``), ``markdownlint-cli2``
itself lives in ``.github/pre-commit-ci.yaml`` (not the offline gate,
``.pre-commit-config.yaml``) because it needs Node.js and a remote git
clone that cannot run in a network-isolated sandbox. That left the
offline gate with no MD049 check, so a sandboxed coding agent had no
deterministic way to catch single-asterisk emphasis before pushing:
PR #846 introduced ``*proposal*`` and ``*the*`` in
``.fullsend/README.md``, review added a third instance (``*and*``), and
``pre-commit run --files`` passed cleanly (the hook that would have
caught it is CI-only) while CI's ``make -f ci/Makefile lint`` failed with
6 ``MD049`` errors, blocking an already-approved PR. This check closes
that gap with a standard-library-only, offline equivalent (see issue
#856).

What counts as a violation here: a CommonMark emphasis span (not a
strong-emphasis span -- ``.github/markdownlint-cli2.yaml`` configures
``MD050/strong-style`` with ``style: asterisk``, so ``**text**`` is
compliant and untouched) opened and closed by a single, unescaped ``*``
character. Detection mirrors CommonMark's delimiter-run flanking rules
(a left-flanking run may open, a right-flanking run may close; the
start and end of a line count as whitespace) applied to runs of exactly
one literal ``*``:

- A ``*`` run inside an inline code span (any number of backticks,
  matched to a same-length closing run, mirroring
  ``scripts/markdown_fence.py``'s fenced-block matching but scoped to one
  line) or a fenced code block (``scripts/markdown_fence.py``'s
  ``fenced_code_mask``, shared with
  ``scripts/check_markdown_atx_headings.py`` and
  ``scripts/check_markdown_line_length.py``) is not a delimiter.
- A backslash-escaped ``*`` (``\\*``) is not a delimiter.
- A ``*`` run of length 2 or more (``**strong**``, or the combined
  strong+emphasis ``***text***``) is not a single-asterisk delimiter and
  is skipped; see the triple-asterisk limitation below.
- A ``*`` that cannot open or close under the flanking rules -- for
  example a list bullet (``* item``: followed by whitespace, so it
  cannot open) or a lone ``*`` surrounded by spaces (``5 * 3``: neither
  flanking condition holds) -- needs no special-case handling; the
  flanking check alone excludes it.
- Mirroring markdownlint's MD049 exemption for a ``style: underscore``
  target (see ``_is_intraword_exempt``): a span touching a word
  character immediately outside either delimiter (``some*word*here``,
  ``some*word* here``, ``some *word*here``) is not flagged, because
  underscore cannot open or close emphasis inside a word in CommonMark
  (converting such a span to ``_word_`` would silently stop being
  emphasis). A line consisting only of underscore-delimited intraword
  text (``words_like_this_one``) is not CommonMark emphasis at all and
  is never a candidate.
- A YAML frontmatter block at the top of the file
  (``scripts/frontmatter.py``'s ``split_frontmatter``, matching
  ``scripts/check_markdown_line_length.py``) is excluded entirely: it is
  YAML, not Markdown prose, and a flow-sequence alias such as
  ``[*ref]`` is not emphasis.
- Table rows and blockquote and heading prefixes are not masked: unlike
  MD013 (line length), MD049 still applies inside a GFM table cell, a
  blockquote, or a heading, because markdownlint still parses that text
  as inline Markdown (verified against markdownlint-cli2 v0.24.2).

Known differences from markdownlint (documented limits, not an attempt
to reproduce the full rule):

- A combined strong+emphasis triple-asterisk run (``***text***``) is not
  detected. markdownlint's micromark parser splits the run into a
  strong delimiter and an emphasis delimiter that do not align with
  either edge of the literal ``***``; approximating that split is out of
  scope for this check's single-pass, run-length-1 matching. Rare in
  prose; write ``_**text**_`` or ``**_text_**`` instead if a mix is
  needed.
- A delimiter run is matched against its nearest unmatched opener on the
  same line only; an emphasis span that CommonMark would let open on one
  line and close on another is not detected (mirrors the per-line scope
  of ``scripts/check_markdown_atx_headings.py`` and
  ``scripts/check_markdown_line_length.py``, neither of which models
  inline constructs that span lines either).
- HTML blocks and math blocks are not masked, matching
  ``scripts/check_markdown_atx_headings.py``'s MD018 check: both sides
  agree on this (markdownlint's MD049 does not exempt them either), so
  this is not actually a divergence, just worth naming alongside the
  other known limits.
- This check does not implement CommonMark's "multiple of 3" rule, which
  resolves some ambiguous nestings of mixed-length delimiter runs
  (relevant mainly to the triple-asterisk case above); only runs of
  exactly one ``*`` are matched, using a simple nearest-opener stack.

The fixture corpus in ``tests/fixtures/markdownlint_parity/`` and
``scripts/test_markdown_gate_parity.py`` (issue #884) pin the shapes
where this check and markdownlint agree, checked against a live
markdownlint-cli2 in CI; the corpus deliberately excludes the
triple-asterisk and cross-line shapes above.

Under ADR-0005, the ``markdown_fence``, ``markdown_scan``, and
``frontmatter`` imports are deferred to function bodies rather than
module scope, mirroring
``scripts/check_markdown_line_length.py``'s ``find_violations`` and
``check``; ``scripts/check_gate_invariant.py``'s ``HELPER_CONSUMERS``
declares this module a consumer of all three shared helpers. The inline
code-span matching in ``_code_span_mask`` and the CommonMark
flanking-delimiter logic in ``_flanking``/``_is_intraword_exempt`` are
local to this module -- no other checker needs them (yet), so they are
not promoted to a shared helper.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# CommonMark's definition of a "punctuation character": any Unicode
# general category P* (punctuation) or S* (symbol) character. This
# matches every ASCII punctuation character too (verified: each of
# string.punctuation falls under a P or S subcategory).
_PUNCTUATION_CATEGORIES = ("P", "S")

# Paths excluded from repository-wide Markdown scans, matching the
# ``exclude:`` pattern registered in ``.pre-commit-config.yaml``. The
# parity fixture corpus under ``tests/fixtures/markdownlint_parity/`` is
# intentionally non-compliant and is excluded here as well.
# ``.github/markdownlint-cli2.yaml`` does not ignore it; the parity
# oracle (``scripts/test_markdown_gate_parity.py``) must lint it.
_DEFAULT_EXCLUDE = re.compile(
    r"^(\.agents/|\.claude/|\.github/pull_request_template\.md|validator/vendor/|tests/fixtures/markdownlint_parity/)"
)


def _is_whitespace(character: str | None) -> bool:
    """Return True when *character* is None (a line boundary) or whitespace."""
    return character is None or character.isspace()


def _is_punctuation(character: str | None) -> bool:
    """Return True when *character* is a Unicode punctuation or symbol character."""
    return (
        character is not None
        and unicodedata.category(character)[0] in _PUNCTUATION_CATEGORIES
    )


def _escaped_mask(line: str) -> list[bool]:
    """Return a per-character mask that is True for a backslash-escaped character.

    Mirrors CommonMark backslash escapes: a ``\\`` makes the following
    character literal, including a second backslash (``\\\\`` is one
    literal backslash followed by an unescaped next character).
    """
    mask = [False] * len(line)
    index = 0
    length = len(line)
    while index < length:
        if line[index] == "\\" and index + 1 < length:
            mask[index + 1] = True
            index += 2
        else:
            index += 1
    return mask


def _code_span_mask(line: str, escaped: list[bool]) -> list[bool]:
    """Return a per-character mask that is True inside an inline code span.

    Mirrors CommonMark's code span rule: a backtick run of length N opens
    a span that only a same-length, unescaped backtick run can close
    (``scripts/markdown_fence.py`` applies the same same-length-run rule
    to a fenced block's opening and closing delimiters). An opening run
    with no matching closer is not masked -- the backticks are literal
    text, same as markdownlint. Unlike a fenced code block, this masking
    is scoped to one line: a code span that CommonMark would let
    continue onto a following line is not detected (see the module
    docstring's known differences).
    """
    mask = [False] * len(line)
    length = len(line)
    index = 0
    while index < length:
        if line[index] == "`" and not escaped[index]:
            start = index
            while index < length and line[index] == "`" and not escaped[index]:
                index += 1
            open_length = index - start
            search = index
            closed = False
            while search < length:
                if line[search] == "`" and not escaped[search]:
                    close_start = search
                    while (
                        search < length and line[search] == "`" and not escaped[search]
                    ):
                        search += 1
                    if search - close_start == open_length:
                        for position in range(start, search):
                            mask[position] = True
                        index = search
                        closed = True
                        break
                else:
                    search += 1
            if not closed:
                index = start + open_length
        else:
            index += 1
    return mask


def _asterisk_runs(
    line: str, escaped: list[bool], code_masked: list[bool]
) -> list[tuple[int, int]]:
    """Return ``(start, length)`` for each maximal run of literal ``*`` in *line*.

    An escaped ``*`` or one inside an inline code span is not a
    delimiter and does not start or extend a run.
    """
    runs: list[tuple[int, int]] = []
    length = len(line)
    index = 0
    while index < length:
        if line[index] == "*" and not escaped[index] and not code_masked[index]:
            start = index
            while (
                index < length
                and line[index] == "*"
                and not escaped[index]
                and not code_masked[index]
            ):
                index += 1
            runs.append((start, index - start))
        else:
            index += 1
    return runs


def _char_at(line: str, index: int) -> str | None:
    """Return the character at *index*, or None past either end of *line*."""
    if index < 0 or index >= len(line):
        return None
    return line[index]


def _flanking(line: str, start: int, run_length: int) -> tuple[bool, bool]:
    """Return ``(can_open, can_close)`` for the ``*`` run at *start*/*run_length*.

    Mirrors CommonMark's left-flanking/right-flanking delimiter run
    rules, used unchanged for a ``*`` run (which, unlike ``_``, has no
    extra same-character intraword restriction on where it may open or
    close -- see ``_is_intraword_exempt`` for the separate MD049
    reporting exemption). The start and end of a line count as
    whitespace, matching CommonMark's inline boundary handling.
    """
    before = _char_at(line, start - 1)
    after = _char_at(line, start + run_length)
    before_whitespace = _is_whitespace(before)
    before_punctuation = _is_punctuation(before)
    after_whitespace = _is_whitespace(after)
    after_punctuation = _is_punctuation(after)
    left_flanking = (not after_whitespace) and (
        not after_punctuation or before_whitespace or before_punctuation
    )
    right_flanking = (not before_whitespace) and (
        not before_punctuation or after_whitespace or after_punctuation
    )
    return left_flanking, right_flanking


def _is_intraword_exempt(
    line: str, opener: tuple[int, int], closer: tuple[int, int]
) -> bool:
    """Return True when converting *opener*/*closer* to underscore changes meaning.

    Mirrors markdownlint's MD049 exemption for a ``style: underscore``
    target: underscore cannot open or close emphasis inside a word in
    CommonMark, so a single-asterisk span touching a word character
    immediately outside either delimiter is left alone.
    """
    open_start, _open_length = opener
    close_start, close_length = closer
    before = _char_at(line, open_start - 1)
    after = _char_at(line, close_start + close_length)
    word_before = before is not None and (before.isalnum() or before == "_")
    word_after = after is not None and (after.isalnum() or after == "_")
    return word_before or word_after


def _line_spans(line: str) -> list[tuple[int, str, str]]:
    """Return ``(column, original, replacement)`` for each MD049 span in *line*.

    *column* is the 1-based column of the span's opening ``*``. A span is
    a matched pair of length-1 ``*`` delimiter runs: the nearer unmatched
    opener (left-flanking run) is paired with each closer (right-flanking
    run) in line order. A run of length 2 or more is not a single-asterisk
    delimiter and is skipped entirely -- it neither opens nor closes a
    span here, so (for example) the outer pair in
    ``*emphasis with **strong** inside*`` still matches correctly.
    """
    escaped = _escaped_mask(line)
    code_masked = _code_span_mask(line, escaped)
    runs = _asterisk_runs(line, escaped, code_masked)

    stack: list[tuple[int, int]] = []
    spans: list[tuple[int, str, str]] = []
    for run in runs:
        _start, run_length = run
        if run_length != 1:
            continue
        can_open, can_close = _flanking(line, *run)
        if can_close and stack:
            opener = stack.pop()
            if not _is_intraword_exempt(line, opener, run):
                open_start, _open_length = opener
                close_start, close_length = run
                original = line[open_start : close_start + close_length]
                replacement = "_" + line[open_start + 1 : close_start] + "_"
                spans.append((open_start + 1, original, replacement))
        elif can_open:
            stack.append(run)
    spans.sort(key=lambda span: span[0])
    return spans


def find_violations(text: str) -> list[tuple[int, str]]:
    """Return ``(line_number, line_text)`` for each line with an MD049 span.

    One entry per violating line (not per span), matching the shared
    offline-checker contract ``scripts/test_markdown_gate_parity.py``
    relies on. ``check()`` below calls ``_line_spans`` again on each
    returned line to report the column and replacement text a span
    needs.

    A YAML frontmatter block at the top of *text* is excluded entirely.
    Lines inside a fenced code block are also excluded.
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
        if fenced[index]:
            continue
        if _line_spans(line):
            violations.append((line_offset + index + 1, line))
    return violations


def check(files: list[str] | None) -> int:
    """Return 0 when none of *files* contain an MD049-triggering span.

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
            for column, original, replacement in _line_spans(line):
                print(
                    f"{rel_path}:{line_number}:{column}: asterisk emphasis "
                    f"'{original}' should be '{replacement}' (MD049). Use "
                    "underscore emphasis instead of asterisk emphasis.",
                    file=sys.stderr,
                )

    if had_violation:
        return 1
    print(f"{len(targets)} Markdown file(s) OK.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check Markdown files for asterisk emphasis."""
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
