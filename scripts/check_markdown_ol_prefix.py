#!/usr/bin/env python3
"""Fail if a Markdown ordered list item has an invalid prefix number (MD029).

Used as the ``check-markdown-ol-prefix`` local pre-commit hook. PR #1210's
Fix Round 2 (commit ``c47c774``) split the specification rollback protocol
in ``docs/architecture/ProtoBotV2.md`` into a specification pull request
section (steps 1-3) and a companion implementation pull request section,
inserting a prose paragraph between them before step 4. CommonMark (and
markdownlint) treat the ordered list item following an intervening
paragraph as starting a *new* list, so step 4 needed to restart its prefix
at ``1.``, not continue as ``4.``. ``pre-commit run --files`` passed
cleanly (the offline gate had no MD029 check), and the mistake surfaced
only at merge-time CI's ``markdownlint-cli2`` (``.github/pre-commit-ci.yaml``)
under ``MD029/ol-prefix``, triggering an extra fix/review round (issue
#1237). This check closes that gap with a standard-library-only, offline
equivalent of ``.github/markdownlint-cli2.yaml``'s (unconfigured, so
default) ``MD029`` rule, whose default style is ``one_or_ordered``.

Under ``one_or_ordered``, the first item of every ordered list must use
the prefix ``1`` (a list of two or more items may instead start at ``0``
and count up, ``0, 1, 2, ...``; see ``_ideal_expected``). The style for the remainder of that list is then
inferred from its second item: a second item of ``1`` locks the list to
the ``one`` style (every item must use ``1``); a second item of ``2``
locks it to the ``ordered`` style (items must increase by one: ``1, 2,
3, ...``); any other second-item value falls back to the ``ordered``
style, matching markdownlint-cli2 v0.24.2's behavior (verified against
the live oracle -- see ``scripts/test_markdown_gate_parity.py``). Once a
list's style is resolved, every later item is compared against its
*ideal* position in that style's sequence, not against the previous
item's actual (possibly already-wrong) value, so a single bad prefix
does not cascade into a run of spurious follow-on violations beyond what
markdownlint itself reports.

A "list" here is a maximal run of ordered-list item lines at the same
indentation column that are not separated by an interrupting block.
Mirroring CommonMark's block rules at the level of rigor this
repository's other offline Markdown checks apply (see the "Known
differences" section below, not a full CommonMark implementation):

- A deeper-indented ordered-list item line (at or past the enclosing
  item's content column) starts an independent, separately-numbered
  nested list; a shallower item line closes any deeper lists first,
  then either continues a matching-indent, matching-kind sibling list
  or starts a new list at that column.
- A bullet list item (``-``, ``*``, or ``+``) is tracked the same way,
  sharing the indentation/nesting stack with ordered lists, but is never
  itself numbered: unlike an ordered-list item, CommonMark lets a bullet
  item interrupt an open paragraph unconditionally, and a bullet item
  occupying the same column as an open ordered (or differently-bulleted)
  list simply replaces it rather than extending its numbering.
- An ATX heading, a blockquote marker, a thematic break, or an HTML
  comment (``_html_comment_masks`` below) always closes an open list
  once its own indentation falls short of the list's content column,
  even with no blank line before it -- mirroring CommonMark's rule that
  a block start is never a lazy paragraph continuation. None of these
  four ever leaves behind an open paragraph (see the next point).
- CommonMark allows an ordered-list item to *interrupt* an
  immediately-preceding open paragraph (no blank line between them, and
  the paragraph was not itself already closed by one of the four
  constructs above) only when that item's own prefix is ``1``. A
  would-be new list item -- whether it would start a fresh top-level
  list or a new nested list -- with any other prefix is not treated as
  a list item at all in that position; it is ordinary paragraph text
  instead, and the paragraph (and whatever list item it belongs to,
  bullet or ordered) continues unaffected. This matters even when the
  open paragraph belongs to a *bullet* item: in
  ``docs/decisions/0005-commit-hook-framework.md:728-730``, a bullet
  item's wrapped continuation text is immediately followed, with no
  blank line, by ``120000. Changes to ...`` (a file-mode number, not a
  list item); markdownlint-cli2 treats it as plain text, not a new list,
  so no MD029 violation is reported there (verified against the live
  oracle). A bullet item has no such restriction and can always
  interrupt.
- Continuing an *already open* list (a sibling item of the same kind at
  a matching indentation column) is not an interruption and is
  unaffected by the previous rule, regardless of what prefix it uses --
  a tight list such as ``1. a`` immediately followed by ``5. b`` (no
  blank line) still registers ``5`` as the list's second item and is
  evaluated by the usual sequencing rule above.
- Replacing an open list with a different list kind at the same
  indentation column (for example, an ordered-list item immediately
  following an open bullet list at the same column) ends the preceding
  list and begins a new list of that kind; it is not treated as
  paragraph continuation prose. If the incoming ordered item does not
  start at ``1``, it begins an improperly sequenced list and is flagged
  under MD029 (matching markdownlint-cli2).
- Any other line (ordinary prose, or a blocked would-be list item per
  the interruption rule above) only closes an open list when a blank
  line precedes it and its own indentation falls short of the list's
  content column; immediately following prose (no blank line) is a lazy
  continuation of the list's last paragraph and never closes it, even
  when under-indented.
- A line indented far enough past the open list's content column is
  itself treated as the list's continuation content and never closes
  it, whether or not a blank line precedes it.

A leading YAML frontmatter block (via ``scripts/frontmatter.py``'s
``split_frontmatter``) is excluded entirely, matching markdownlint's
default frontmatter handling (it is YAML, not Markdown prose).

Fenced code blocks (backtick and tilde, via ``scripts/markdown_fence.py``)
and the interior of a multi-line HTML comment are skipped: a line inside
either is treated as though it were not present at all, so an example
such as ``3. Not a real list item`` quoted inside a fence or a comment
is never mistaken for a live ordered-list item. An opening fence line or
an opening HTML comment line acts as a block start -- closing any open
list it no longer fits inside and closing any open paragraph, matching
CommonMark.

Known differences from markdownlint (documented limits, not an attempt
to reproduce the full rule):

- Markdownlint inline configuration comments (directives such as
  ``<!-- markdownlint-disable-next-line MD029 -->`` or
  ``<!-- markdownlint-disable MD029 -->``) are not parsed or honored;
  the offline check evaluates list item sequencing without directive
  masking.
- Changing the ordered-list marker delimiter (``.`` vs ``)``) between
  two same-indentation items is not treated as starting a new list; both
  delimiters feed one shared numbering sequence. CommonMark actually
  starts a new list on a delimiter change, but this repository's prose
  does not mix delimiters within one list, so this divergence has no
  observed impact.
- Indented (four-or-more-space) code blocks are not specially
  recognized; an indented block's content is instead treated through
  the generic nested-list-or-continuation indentation rules above. A
  false "nested list" could result from digits-and-delimiter text
  inside such a block; this repository's prose does not use indented
  code blocks (it uses fenced blocks throughout), so this has no
  observed impact. A setext heading underline (``===`` or ``---``
  directly under a paragraph line) is likewise not specially
  recognized as a heading, though a ``---``/``___``/``***`` underline
  still closes an open list via the thematic-break check.
- A blockquote's own internal content (continuation lines using ``>``
  prefixes) is not specially tracked as its own nested container; only
  the blockquote marker line's effect of always closing a shallower
  open list is modeled, matching this repository's observed Markdown
  shapes.
- Tab characters in leading indentation are not expanded or counted;
  only literal space characters contribute to a line's indentation
  column. This repository's Markdown sources use spaces throughout.

The fixture corpus in ``tests/fixtures/markdownlint_parity/`` and
``scripts/test_markdown_gate_parity.py`` (issue #884) pin the shapes
where this check and markdownlint agree, checked against a live
markdownlint-cli2 in CI.

Under ADR-0005, the ``markdown_fence``, ``frontmatter``, and
``markdown_scan`` imports are deferred to function bodies rather than
module scope, mirroring ``scripts/check_markdown_line_length.py``'s
``find_violations`` and ``check``;
``scripts/check_gate_invariant.py``'s ``HELPER_CONSUMERS`` declares this
module a consumer of these shared helpers.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Paths excluded from repository-wide Markdown scans, matching the
# ``exclude:`` pattern registered in ``.pre-commit-config.yaml``. The
# parity fixture corpus under ``tests/fixtures/markdownlint_parity/`` is
# intentionally non-compliant and is excluded here as well.
# ``.github/markdownlint-cli2.yaml`` does not ignore it; the parity
# oracle (``scripts/test_markdown_gate_parity.py``) must lint it.
_DEFAULT_EXCLUDE = re.compile(
    r"^(\.agents/|\.claude/|\.github/pull_request_template\.md|validator/vendor/|tests/fixtures/markdownlint_parity/)"
)

# An ordered list item marker: up to 9 digits, '.' or ')', then either at
# least one space/tab (optionally followed by content) or the end of the
# line (an "empty" item marker, still valid per CommonMark).
_OL_MARKER = re.compile(r"^( *)(\d{1,9})([.)])(?:([ \t]+)(\S.*)?)?$")

# A bullet list item marker: '-', '*', or '+', then either at least one
# space/tab (optionally followed by content) or the end of the line.
# Checked only when _OL_MARKER does not match, so a run such as '---'
# (no space after the first '-') never matches here; it is classified as
# a thematic break instead, by _is_block_start below.
_BULLET_MARKER = re.compile(r"^( *)([-*+])(?:([ \t]+)(\S.*)?)?$")

# Block-starting constructs that always close an open list once a line's
# indentation falls short of the list's content column, even with no
# blank line before it (CommonMark: a block start is never a lazy
# paragraph continuation), and that never leave behind an open paragraph
# an ordered-list item could attempt to interrupt. Applied to a line
# with its leading spaces already stripped. A list item (ordered or
# bullet) is handled separately by the caller, since -- unlike these
# three -- a list item's own content is itself an open paragraph that a
# later line may continue or interrupt.
_HEADING = re.compile(r"^#{1,6}(?:[ \t]|$)")
_BLOCKQUOTE = re.compile(r"^>")
_THEMATIC_BREAK = re.compile(r"^(?:-[ \t]*){3,}$|^(?:\*[ \t]*){3,}$|^(?:_[ \t]*){3,}$")

_INLINE_HTML_COMMENT = re.compile(r"<!--.*?-->")


def _html_comment_masks(lines: list[str]) -> tuple[list[bool], list[bool]]:
    """Return ``(skip, opens)`` masks describing each line's HTML-comment role.

    ``skip[i]`` is True for a line that is entirely inside an
    already-open multi-line comment -- an interior continuation line, or
    the line where such a comment closes (tracking comment open/close
    markers across lines, several on one line handled, mirroring
    ``scripts/check_adr_amendments.py``'s own ``_html_comment_mask``, not
    shared as a common helper). These lines are treated as though wholly
    absent: nothing can happen while already inside an HTML comment
    block.

    ``opens[i]`` is True for a line that *starts* a comment while not
    already inside one, and whose content -- once every complete,
    same-line ``<!-- ... -->`` span is removed -- is otherwise blank.
    This covers both a self-contained single-line comment (for example
    ``<!-- case: example -->``, this fixture corpus's own convention)
    and the opening line of a multi-line comment. Per CommonMark, an
    HTML comment is a block-level construct (an HTML block), so such a
    line is handled as a block start by the caller -- closing any open
    list and leaving no open paragraph behind -- even though it carries
    no visible content of its own. A line where a comment starts but
    other visible text shares the line is left for the caller's regular
    line handling instead (not covered by either mask): a comment
    embedded mid-paragraph is rare enough in this repository's prose
    that this check does not special-case it.
    """
    skip: list[bool] = []
    opens: list[bool] = []
    in_comment = False
    for line in lines:
        starts_inside = in_comment
        idx = 0
        while idx < len(line):
            if in_comment:
                close = line.find("-->", idx)
                if close < 0:
                    break
                in_comment = False
                idx = close + 3
            else:
                open_at = line.find("<!--", idx)
                if open_at < 0:
                    break
                in_comment = True
                idx = open_at + 4
        skip.append(starts_inside)
        if starts_inside:
            opens_line = False
        elif in_comment:
            # Opens a comment that continues past this line: everything
            # from the opening marker onward is inside the comment by
            # definition, so only the text before it need be blank.
            opens_line = line[: line.find("<!--")].strip() == ""
        else:
            # Not inside a comment before or after this line: any
            # comment(s) on it must open and close within it. Blank once
            # every complete span is removed means the line is wholly
            # one or more self-contained comments.
            opens_line = (
                "<!--" in line and _INLINE_HTML_COMMENT.sub("", line).strip() == ""
            )
        opens.append(opens_line)
    return skip, opens


def _is_block_start(stripped: str) -> bool:
    """Return True when *stripped* (indentation already removed) starts a block.

    Covers the three constructs that always interrupt an open list and
    never leave an open paragraph behind: an ATX heading, a blockquote
    marker, or a thematic break. (An HTML comment is a fourth such
    construct, handled separately by the caller via
    ``_html_comment_masks``.)
    """
    return bool(
        _HEADING.match(stripped)
        or _BLOCKQUOTE.match(stripped)
        or _THEMATIC_BREAK.match(stripped)
    )


def _marker_content_indent(
    indent_text: str, marker_width: int, spaces: str | None
) -> int:
    """Return the column where a matched list item's content begins.

    Mirrors CommonMark's list item content-indent rule: the marker
    column, plus the marker's own width, plus the whitespace that
    follows it (capped at 4 so an item marker followed by very wide
    whitespace does not require absurdly deep nesting to count as a
    child list), with a minimum of one space. An "empty" item marker
    (no content on the same line) also counts one virtual space.
    """
    if spaces is None:
        spacer = 1
    else:
        spacer = len(spaces) if len(spaces) <= 4 else 1
    return len(indent_text) + marker_width + spacer


def _ideal_expected(items: list[tuple[int, int]]) -> list[int]:
    """Return the ideal expected prefix for each item in one list's *items*.

    *items* is ``(line_number, actual_prefix)`` in document order.
    Mirrors markdownlint-cli2 v0.24.2's ``one_or_ordered`` MD029 style,
    verified against the live oracle (see the module docstring): the
    first item must be ``1``; the second item's actual value resolves
    the style for the rest of the list (``1`` locks ``one``, ``2`` locks
    ``ordered``, anything else falls back to ``ordered``); every later
    item is then compared against its ideal position in that style, not
    against the previous item's actual value.

    A list of two or more items whose first item is ``0`` is the one
    exception (verified against the live oracle): it counts up from
    ``0`` (``0, 1, 2, ...``) whatever the second item says, so
    ``0. 1. 2.`` is clean while ``0. 0. 0.`` flags its second and third
    items. A lone ``0.`` item is still flagged.
    """
    if len(items) >= 2 and items[0][1] == 0:
        return list(range(len(items)))
    expected: list[int] = []
    style: str | None = None
    for index, (_line, actual) in enumerate(items):
        if index == 0:
            expected.append(1)
        elif index == 1:
            style = "one" if actual == 1 else "ordered"
            expected.append(1 if style == "one" else 2)
        else:
            expected.append(1 if style == "one" else index + 1)
    return expected


class _ListStack:
    """The open ordered/bullet list frames, indentation-nested.

    Each frame is ``{"kind" ('ol' or 'ul'), "indent", "content_indent",
    "items"}``. ``items`` (populated only for ``'ol'`` frames) is a list
    of ``(line_number, actual_prefix)`` in document order. Both list
    kinds share one stack: a bullet item's own content is an open
    paragraph too (see the docs/decisions/0005-commit-hook-framework.md:728-730
    case in the module docstring), so a shallower ordered-list candidate nested inside an
    open bullet item must still be checked against the
    paragraph-interruption rule, which needs the bullet's own content
    column. Splitting this out of ``find_violations`` keeps that
    function's own cyclomatic complexity within AGENTS.md Rule 2's
    ceiling; each method here is independently simple.
    """

    def __init__(self) -> None:
        self._frames: list[dict[str, object]] = []
        self.finished: list[list[tuple[int, int]]] = []

    def frame(self, index: int) -> dict[str, object]:
        return self._frames[index]

    def find_anchor(self, line_indent: int) -> int | None:
        """Return the index of the deepest open frame at or above *line_indent*."""
        for candidate in range(len(self._frames) - 1, -1, -1):
            if self._frames[candidate]["indent"] <= line_indent:  # type: ignore[operator]
                return candidate
        return None

    def close_deeper_than(self, frame_index: int | None) -> None:
        """Close every open frame deeper than *frame_index* (None: all)."""
        floor = -1 if frame_index is None else frame_index
        while len(self._frames) - 1 > floor:
            self.finished.append(self._frames.pop()["items"])  # type: ignore[arg-type]

    def close_frames_below(self, content_indent_floor: int) -> None:
        while (
            self._frames and content_indent_floor < self._frames[-1]["content_indent"]
        ):  # type: ignore[operator]
            self.finished.append(self._frames.pop()["items"])  # type: ignore[arg-type]

    def extend_sibling(
        self,
        frame_index: int,
        kind: str,
        content_indent: int,
        item: tuple[int, int] | None,
    ) -> None:
        frame = self._frames[frame_index]
        if kind == "ol" and item is not None:
            frame["items"].append(item)  # type: ignore[union-attr]
        frame["content_indent"] = content_indent

    def push(
        self, kind: str, indent: int, content_indent: int, item: tuple[int, int] | None
    ) -> None:
        self._frames.append(
            {
                "kind": kind,
                "indent": indent,
                "content_indent": content_indent,
                "items": [item] if kind == "ol" and item is not None else [],
            }
        )


def _describe_marker(
    ol_match: re.Match[str] | None, bullet_match: re.Match[str] | None, indent: int
) -> tuple[str, int | None, int]:
    """Return ``(kind, number, content_indent)`` for a matched list marker line."""
    if ol_match:
        number: int | None = int(ol_match.group(2))
        marker_width = len(ol_match.group(2)) + 1
        spaces = ol_match.group(4)
        kind = "ol"
    else:
        assert bullet_match is not None
        number = None
        marker_width = 1
        spaces = bullet_match.group(3)
        kind = "ul"
    content_indent = _marker_content_indent(" " * indent, marker_width, spaces)
    return kind, number, content_indent


def _resolve_list_action(
    stack: _ListStack,
    indent: int,
    kind: str,
    number: int | None,
    prev_is_paragraph_like: bool,
) -> tuple[str, int | None]:
    """Return ``(action, anchor_index)`` for a list marker line.

    *action* is one of ``"sibling"`` (continues an open list of the same
    kind at the same column), ``"replace"`` (a different-kind list at
    the same column ends and this one begins), ``"nested-new"`` (a new
    list nested inside the anchor frame's content), ``"top-new"`` (a new
    top-level list), or ``"blocked"``/``"ambiguous"`` (not a recognized
    list item here; the caller falls through to generic line handling).
    """
    anchor_index = stack.find_anchor(indent)
    if anchor_index is None:
        action = "top-new" if indent <= 3 else "ambiguous"
    else:
        anchor = stack.frame(anchor_index)
        if anchor["indent"] != indent:
            action = "nested-new" if indent >= anchor["content_indent"] else "ambiguous"  # type: ignore[operator]
        elif anchor["kind"] == kind:
            action = "sibling"
        else:
            # Same column, different list kind: the open list ends and
            # a new one of this kind begins; not a paragraph
            # interruption.
            action = "replace"

    if (
        kind == "ol"
        and action in ("nested-new", "top-new")
        and prev_is_paragraph_like
        and number != 1
    ):
        # Cannot interrupt the open paragraph; this line is ordinary
        # text, not a new list item. A bullet item has no such
        # restriction (CommonMark lets any bullet item interrupt a
        # paragraph unconditionally).
        action = "blocked"
    return action, anchor_index


def _apply_list_action(
    stack: _ListStack,
    action: str,
    anchor_index: int | None,
    kind: str,
    indent: int,
    content_indent: int,
    item: tuple[int, int] | None,
) -> bool:
    """Apply *action* to *stack*; return True when it was a recognized list item."""
    if action == "sibling":
        assert anchor_index is not None
        stack.close_deeper_than(anchor_index)
        stack.extend_sibling(anchor_index, kind, content_indent, item)
        return True
    if action in ("replace", "nested-new", "top-new"):
        limit: int | None
        if action == "nested-new":
            limit = anchor_index
        elif action == "replace" and anchor_index is not None:
            limit = anchor_index - 1
        else:
            limit = None
        stack.close_deeper_than(limit)
        stack.push(kind, indent, content_indent, item)
        return True
    # "ambiguous" or "blocked": not a recognized list item here.
    return False


def _handle_non_item_line(
    stack: _ListStack, stripped: str, indent: int, prev_blank: bool
) -> bool:
    """Handle a line that is not a recognized list item; return new paragraph state.

    A block start (heading, blockquote marker, or thematic break)
    always closes a list it no longer fits inside and leaves no open
    paragraph behind. Ordinary prose does the same only after a blank
    line; otherwise it is a lazy continuation of the list's last
    paragraph (or a blocked would-be list item, which is exactly such a
    continuation) and never closes anything.
    """
    if _is_block_start(stripped):
        stack.close_frames_below(indent)
        return False
    if prev_blank:
        stack.close_frames_below(indent)
    return True


def _collect_violations(
    finished_lists: list[list[tuple[int, int]]], lines: list[str]
) -> list[tuple[int, str]]:
    """Return ``(line_number, line_text)`` for every mis-sequenced item."""
    violations: list[tuple[int, str]] = []
    for items in finished_lists:
        if not items:
            continue
        for (line_number, actual), expected in zip(items, _ideal_expected(items)):
            if actual != expected:
                violations.append((line_number, lines[line_number - 1]))
    violations.sort(key=lambda entry: entry[0])
    return violations


def _process_marker_line(
    stack: _ListStack, raw_line: str, index: int, prev_is_paragraph_like: bool
) -> bool:
    """Try to process *raw_line* as a list marker line; return True if handled."""
    ol_match = _OL_MARKER.match(raw_line)
    bullet_match = None if ol_match else _BULLET_MARKER.match(raw_line)
    if not (ol_match or bullet_match):
        return False
    indent = len(raw_line) - len(raw_line.lstrip(" "))
    kind, number, content_indent = _describe_marker(ol_match, bullet_match, indent)
    action, anchor_index = _resolve_list_action(
        stack, indent, kind, number, prev_is_paragraph_like
    )
    item = (index + 1, number) if kind == "ol" and number is not None else None
    return _apply_list_action(
        stack, action, anchor_index, kind, indent, content_indent, item
    )


def _fence_masks(lines: list[str]) -> tuple[list[bool], list[bool]]:
    """Return ``(fenced, opens)`` masks describing each line's fenced-code role.

    ``fenced[i]`` is True for lines inside a fenced code block, including
    the opening and closing delimiter lines themselves.

    ``opens[i]`` is True for a line that opens a fenced code block while
    not already inside one.
    """
    try:
        from markdown_fence import closes_fence, fence_opener
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.markdown_fence import closes_fence, fence_opener

    fenced: list[bool] = []
    opens: list[bool] = []
    fence: tuple[str, int] | None = None
    for line in lines:
        if fence is None:
            opened = fence_opener(line)
            if opened is not None:
                fence = opened
                opens.append(True)
                fenced.append(True)
            else:
                opens.append(False)
                fenced.append(False)
        else:
            opens.append(False)
            fenced.append(True)
            if closes_fence(line, fence[0], fence[1]):
                fence = None
    return fenced, opens


def _process_line(
    stack: _ListStack,
    raw_line: str,
    index: int,
    masked: bool,
    fence_opens_here: bool,
    comment_opens_here: bool,
    prev_state: tuple[bool, bool],
) -> tuple[bool, bool]:
    """Process one non-blank, non-masked-interior line; return new (blank, paragraph) state.

    *masked* is True for a line inside a fenced code block or the
    interior of a multi-line HTML comment (treated as wholly absent, no
    state change). An opening fence line or opening HTML comment line
    acts as a block start -- closing any open list it no longer fits
    inside and leaving no open paragraph behind. Everything else is
    delegated to ``_process_marker_line`` (list items) or
    ``_handle_non_item_line`` (ordinary prose or block starts), keeping
    this dispatcher itself simple.
    """
    prev_blank, prev_is_paragraph_like = prev_state
    indent = len(raw_line) - len(raw_line.lstrip(" "))
    if fence_opens_here or comment_opens_here:
        stack.close_frames_below(indent)
        return False, False
    if masked:
        return prev_blank, prev_is_paragraph_like
    if raw_line.strip() == "":
        return True, False

    if _process_marker_line(stack, raw_line, index, prev_is_paragraph_like):
        return False, True
    return False, _handle_non_item_line(stack, raw_line[indent:], indent, prev_blank)


def find_violations(text: str) -> list[tuple[int, str]]:
    """Return ``(line_number, line_text)`` for each MD029-triggering line.

    One entry per violating ordered-list item line. Lines inside a
    fenced code block or an HTML comment are treated as though absent.
    Leading YAML frontmatter is excluded entirely, matching markdownlint.
    """
    try:
        from frontmatter import split_frontmatter
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.frontmatter import split_frontmatter

    split = split_frontmatter(text)
    body = split[1] if split is not None else text
    line_offset = text.count("\n", 0, len(text) - len(body)) if split is not None else 0

    full_lines = text.splitlines()
    body_lines = body.splitlines()
    fenced, fence_opens = _fence_masks(body_lines)
    comment_skip, comment_opens = _html_comment_masks(body_lines)

    stack = _ListStack()
    # (prev_blank, prev_is_paragraph_like). prev_is_paragraph_like is
    # True when the immediately preceding processed line left an open
    # paragraph behind -- either ordinary prose or a list item's own
    # marker line (its content is itself a paragraph). CommonMark allows
    # an ordered-list item to interrupt such an open paragraph only when
    # its own prefix is 1 (a bullet item has no such restriction); a
    # heading, blockquote marker, thematic break, HTML comment, code fence,
    # or blank line leaves no open paragraph to protect, so this is False
    # immediately after any of those.
    state = (True, False)

    for index, raw_line in enumerate(body_lines):
        masked = fenced[index] or comment_skip[index]
        is_fence_open = fence_opens[index] and not comment_skip[index]
        is_comment_open = comment_opens[index] and not fenced[index]
        state = _process_line(
            stack,
            raw_line,
            line_offset + index,
            masked,
            is_fence_open,
            is_comment_open,
            state,
        )

    stack.close_deeper_than(None)
    return _collect_violations(stack.finished, full_lines)


def check(files: list[str] | None) -> int:
    """Return 0 when none of *files* contain an MD029-triggering line.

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
            print(
                f"{rel_path}:{line_number}: ordered list item prefix '{line.strip()}' "
                "does not follow valid sequencing (MD029). Restart numbering at "
                "'1.' or continue the sequence from the preceding item.",
                file=sys.stderr,
            )

    if had_violation:
        return 1
    print(f"{len(targets)} Markdown file(s) OK.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check Markdown files for ordered list prefixes."""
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
