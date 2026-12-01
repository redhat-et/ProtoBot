#!/usr/bin/env python3
"""Shared CommonMark fenced-code-block detection for repository check scripts.

``scripts/check_adr_amendments.py`` and
``scripts/check_validator_spec_parity.py`` each need to treat text inside a
fenced code block as inert: a ``#`` comment or an ADR status line quoted
as an example inside a fence must not be mistaken for live heading or
status syntax. This module centralizes that CommonMark fence detection
so new and existing checks share one tested implementation instead of
re-deriving it (see issue #648, which found that
``check_validator_spec_parity.py``'s heading scan had no fence
awareness while ``check_adr_amendments.py`` already carried a correct,
independently-derived copy of the same logic).

Only the Python standard library (``re``) is used, matching
``scripts/git_base.py``.

Public surface:

``FENCE_OPEN``
    Regex matching a CommonMark fence-opening delimiter line: three or
    more backticks or tildes after up to three leading spaces.
``fence_opener``
    Return the ``(character, length)`` of the fence a line opens, or
    ``None`` when the line does not open one.
``closes_fence``
    Return True when a line closes a fence previously opened with a
    given character and length.
``fenced_code_mask``
    Return a per-line boolean mask that is True while a line is inside
    a fenced code block, including the delimiter lines themselves.
"""

from __future__ import annotations

import re

# CommonMark fence opening: three or more backticks or tildes after up
# to three leading spaces.
FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def fence_opener(line: str) -> tuple[str, int] | None:
    """Return ``(character, length)`` when *line* opens a fenced code block.

    A backtick fence info string may not contain backticks
    (CommonMark), so such a line does not open a fence.
    """
    matched = FENCE_OPEN.match(line)
    if matched is None:
        return None
    run = matched.group(1)
    if run[0] == "`" and "`" in line[matched.end() :]:
        return None
    return run[0], len(run)


def closes_fence(line: str, fence_char: str, fence_len: int) -> bool:
    """Return True when *line* closes the fence opened by *fence_char*/*fence_len*.

    A closing fence uses the same character as the opening fence, is at
    least as long, and carries no trailing info text (CommonMark). Only
    spaces and tabs count as no info text; other whitespace, such as a
    non-breaking space, is info text.
    """
    matched = FENCE_OPEN.match(line)
    if matched is None or matched.group(1)[0] != fence_char:
        return False
    if len(matched.group(1)) < fence_len:
        return False
    return line[matched.end() :].strip(" \t") == ""


def fenced_code_mask(lines: list[str]) -> list[bool]:
    """Return a per-line mask that is True while *lines* is inside a fence.

    A fence delimiter line itself is marked True: text may not be hidden in
    the delimiter line, and a marker immediately following the delimiter is
    still inside the fenced block. Fence delimiters follow CommonMark: an
    opening fence is three or more backticks or tildes after up to three
    leading spaces, and only a same-character run of at least the opening
    length with no trailing info text closes it.
    """
    mask: list[bool] = []
    fence: tuple[str, int] | None = None
    for line in lines:
        if fence is None:
            opened = fence_opener(line)
            if opened is not None:
                fence = opened
                mask.append(True)
            else:
                mask.append(False)
        else:
            mask.append(True)
            if closes_fence(line, fence[0], fence[1]):
                fence = None
    return mask
