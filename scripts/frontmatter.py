#!/usr/bin/env python3
"""Shared YAML-frontmatter delimiter extraction for repository checkers.

``scripts/check_skill_frontmatter.py`` needs to isolate the YAML
frontmatter block at the top of a ``.agents/skills/*/SKILL.md`` file before
it parses that block with PyYAML. Issue #748 proposes an equivalent check
for agent definitions under ``.fullsend/agents/*.md``, which need the same
delimiter extraction. This module centralizes that extraction so both
checks share one tested implementation instead of independently-derived
copies (mirroring how ``scripts/markdown_fence.py`` centralizes fenced-code
detection for ``scripts/check_adr_amendments.py`` and
``scripts/check_validator_spec_parity.py``; see issue #648).

This module does not depend on PyYAML: it only locates the frontmatter
block's delimiters and returns the raw text between them. Parsing that
text into structured data is left to the caller, which already declares
its own PyYAML dependency.

Only the Python standard library (``re``) is used.

Public surface:

``split_frontmatter``
    Return the ``(frontmatter_text, body_text)`` pair for a Markdown
    document that opens with a YAML frontmatter block, or ``None`` when
    the document has no such block.
"""

from __future__ import annotations

import re

# A frontmatter delimiter line: exactly "---", optionally followed by
# trailing whitespace. Per common YAML-frontmatter convention (shared by
# Jekyll, Claude Code, and this repository's skill files), the opening
# delimiter must be the first line of the file.
_DELIMITER_LINE = re.compile(r"^---[ \t]*$")


def split_frontmatter(text: str) -> tuple[str, str] | None:
    """Split *text* into its frontmatter block and the remaining body.

    Returns ``(frontmatter_text, body_text)`` when *text* opens with a
    ``---`` delimiter line, followed later by a closing ``---`` delimiter
    line; ``frontmatter_text`` is every line strictly between the two
    delimiters (so it holds no delimiter line itself) and ``body_text`` is
    every line after the closing delimiter. Returns ``None`` when the
    first line is not an opening delimiter, or no closing delimiter line
    follows it -- callers treat either case as "no frontmatter block" and
    report it as missing or malformed, rather than guessing at a partial
    block.
    """
    lines = text.splitlines(keepends=True)
    if not lines or not _DELIMITER_LINE.match(lines[0].rstrip("\r\n")):
        return None
    for index in range(1, len(lines)):
        if _DELIMITER_LINE.match(lines[index].rstrip("\r\n")):
            frontmatter_text = "".join(lines[1:index])
            body_text = "".join(lines[index + 1 :])
            return frontmatter_text, body_text
    return None
