#!/usr/bin/env python3
"""Reject closing issue references in pull-request text and commit messages.

ProtoBotV2.md ("Completion and closure") requires a deterministic template
checker that rejects source and managed issue closing directives in the
pull-request title, the pull-request body, and commit messages whose text
feeds the default-branch merge commit. Closing an issue from a merge is a
lifecycle change; the capability never needs to happen.

Scope: the specification and implementation pull requests.

Fields scanned, in order:

``PR title``
    The pull-request title.
``PR body``
    The pull-request body.
``commit message N``
    The N-th commit message (1-based) in the caller-supplied sequence.

Normalization before matching (wide match, same as the source-control
manager's "Text that GitHub acts on"): every line ending becomes LF,
every remaining Unicode space becomes an ASCII space, and every invisible
format character (Unicode category ``Cf``, such as a zero-width space) is
dropped. The closing-keyword vocabulary follows the same source: GitHub's
nine keywords ``close``, ``closes``, ``closed``, ``fix``, ``fixes``,
``fixed``, ``resolve``, ``resolves``, and ``resolved``, in any letter
case, preceded by a word boundary, followed by an optional colon and at
least one whitespace character, then a reference: ``#12``, ``GH-12``,
``owner/repo#12``, or a GitHub issue URL (``http`` and ``https``, with
extra path suffixes such as ``#issuecomment-1`` tolerated; the
``issues/N`` prefix is what matches). ``closes#1`` (no whitespace) does
not match. There is no code-span or fenced-block exemption: a closing
reference anywhere in the four fields is rejected, fail closed.

Exit codes (used by the ``non-closing`` task in ``ci/run.py``):

``0``
    No closing references found.
``1``
    At least one closing reference was found; one ``::error::`` line per
    violation is printed to stdout, and each violation names the field.
``2``
    Configuration or input failure (for example, the git range cannot be
    resolved or ``COMMIT_MESSAGES`` is not a JSON array of strings).

This module is pure: no environment access, no subprocess, no git. It is
importable without side effects.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

KEYWORDS = (
    "close",
    "closes",
    "closed",
    "fix",
    "fixes",
    "fixed",
    "resolve",
    "resolves",
    "resolved",
)

_SEGMENT = r"[A-Za-z0-9_.-]+"
_NUMBER = r"[0-9]+"
_REFERENCE = (
    rf"(?:#{_NUMBER}"
    rf"|GH-{_NUMBER}"
    rf"|{_SEGMENT}/{_SEGMENT}#{_NUMBER}"
    rf"|https?://github\.com/{_SEGMENT}/{_SEGMENT}/issues/{_NUMBER}"
    r")"
)
_CLOSING_PATTERN = re.compile(
    r"\b(?:" + "|".join(KEYWORDS) + r")\b:?\s+" + _REFERENCE,
    re.IGNORECASE,
)

_LINE_ENDINGS = (
    "\r\n",
    "\r",
    "\v",
    "\f",
    "\x1c",
    "\x1d",
    "\x1e",
    "\x85",
    "\u2028",
    "\u2029",
)


@dataclass(frozen=True)
class CheckResult:
    """The outcome of a closing-reference check."""

    is_valid: bool
    violations: tuple[str, ...]


def _normalize_text(text: str) -> str:
    """Return *text* with line endings, Unicode spaces, and format characters fixed."""
    for ending in _LINE_ENDINGS:
        text = text.replace(ending, "\n")
    out: list[str] = []
    for char in text:
        if unicodedata.category(char) == "Cf":
            continue
        if char != "\n" and char.isspace():
            out.append(" ")
        else:
            out.append(char)
    return "".join(out)


def iter_violations(text: str, field: str) -> list[str]:
    """Return one violation per closing reference in *text*.

    *field* names the field in each violation, for example ``PR title``
    or ``commit message 1``. The matched text is reported as found in
    the normalized text.
    """
    normalized = _normalize_text(text)
    return [
        f"{field} contains closing reference {match.group(0)!r}"
        for match in _CLOSING_PATTERN.finditer(normalized)
    ]


def check_references(
    title: str = "",
    body: str = "",
    commits: Sequence[str] = (),
) -> CheckResult:
    """Check the title, body, and commit messages for closing references."""
    violations: list[str] = []
    violations.extend(iter_violations(title, "PR title"))
    violations.extend(iter_violations(body, "PR body"))
    for index, commit in enumerate(commits, start=1):
        violations.extend(iter_violations(commit, f"commit message {index}"))
    return CheckResult(is_valid=not violations, violations=tuple(violations))
