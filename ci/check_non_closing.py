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
case, preceded by a word boundary, followed by an optional colon with
optional surrounding whitespace, then a reference: ``#12``, ``GH-12``,
``owner/repo#12``, or a GitHub issue or pull-request URL (``http`` and
``https``, any host, with extra path suffixes such as ``#issuecomment-1``
tolerated). No whitespace between the keyword and the reference is
required: ``closes#1`` and ``fixes#12`` match.

Each field is matched across three passes: once on the raw normalized
text, once on a merge-preserving rendered approximation (Markdown
inline links reduced to their text, ``<url>`` autolinks reduced to the
bare URL, HTML tags and comments removed whole, HTML entities unescaped,
emphasis and code punctuation removed), and once on a boundary-preserving
rendered approximation (which additionally inserts separators when
removing tags so plain-text prefixes cannot merge onto entity-encoded
keywords). The rendered passes catch references hidden behind markup or
entities, which the raw pass cannot see. This is wider than documented
GitHub behavior on purpose; every match fails closed.

There is no code-span or fenced-block exemption: a closing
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

import html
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
_URL_PATH = r"(?:issues|pull)/[0-9]+"
_REFERENCE = (
    rf"(?:#{_NUMBER}"
    rf"|GH-{_NUMBER}"
    rf"|{_SEGMENT}/{_SEGMENT}#{_NUMBER}"
    rf"|https?://\S+/{_URL_PATH}"
    r")"
)
_CLOSING_PATTERN = re.compile(
    r"\b(?:" + "|".join(KEYWORDS) + r")\b\s*(?::\s*)?" + _REFERENCE,
    re.IGNORECASE,
)

_INLINE_LINK = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_AUTOLINK = re.compile(r"<(https?://[^>\s]+)>")
_QUOTED_ATTR_VALUE = re.compile(r"""=\s*(?:"([^"]*)"|'([^']*)')""")
_ATTR_VALUE = re.compile(r"""=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")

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

    violations: tuple[str, ...]

    @property
    def is_valid(self) -> bool:
        """True when no closing reference was found."""
        return not self.violations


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


def _strip_tags(text: str, *, separate_tags: bool = False) -> str:
    """Return *text* with every closed ``<...>`` span removed, in one pass.

    Tags and comments spanning multiple lines are removed whole. A tag
    span is opened only when ``<`` is followed by an ASCII letter, ``/``,
    or ``!``; otherwise ``<`` is emitted as text. An unterminated tag
    span is buffered rather than unconditionally dropped: if a new ``<``
    is encountered while already buffering a span, or if the input ends
    while still inside a span with no matching ``>``, the buffered
    characters (including the opening ``<``) are emitted rather than
    discarded, so the text that follows an unmatched tag start stays
    visible to the matcher and an unrelated later ``>`` cannot
    retroactively discard text preceding a subsequent tag. A ``<``
    encountered while already buffering a span ends that span: its
    buffered text (including the opening ``<``) is flushed verbatim,
    followed by an explicit separator so trailing word characters in
    the flushed span cannot merge with subsequent text (for example
    ``<img alt=x<b>fixes&#35;123>``), and the triggering ``<`` is then
    re-evaluated as a possible new tag start in its own right, exactly
    as it would be outside any span.
    This keeps an embedded ``<`` inside an unquoted attribute value (for
    example ``<img alt=x<fixes&#35;123>``) from being mistaken for a
    fresh, attribute-free tag and silently discarded whole -- the
    flushed text keeps the directive visible, and a pseudo-tag with no
    attributes to preserve still keeps any entity reference it
    contains, below. It also keeps a genuine separator tag that follows
    the flushed text (for example the ``<b>`` in
    ``<img alt=fixes<b>#123>``) recognized and stripped as its own tag,
    rather than leaked into the rendered text as literal markup that
    would separate an adjacent keyword and reference. The pass stays
    linear on adversarial input: each character is still buffered or
    emitted at most once.

    When a tag is closed, quoted and unquoted attribute values inside it
    (excluding unquoted values containing ``<``) are preserved so
    entity-encoded closing directives in attribute values remain visible
    to the rendered passes. Tag spans containing entity references (``&``)
    are also preserved so entity-encoded directives outside attribute
    assignments remain visible even when sibling attributes are present.
    Unmatched ``>`` characters outside of any tag span are emitted as text.

    *separate_tags*, when true, also inserts a single space wherever a
    closed tag is removed (as opposed to an unterminated tag span flushed
    verbatim as text) -- the default, merge-preserving pass never does
    this, so that a keyword split across a separator tag (for example
    ``fix<!-- -->es #1``) still reassembles into a single matched word,
    which is the intended wide-match behavior pinned by
    ``RenderedTextPassTests.test_tag_splitting_keyword_rejected``. With
    *separate_tags* true, a plain-text prefix glued directly onto an
    entity-hidden keyword by a top-level separator tag (for example
    ``x<b>fixes&#35;123``, reported in #1249) is exposed as its own
    word instead of silently merging into a non-matching word like
    ``xfixes``. ``find_violations`` checks all three passes, so a true
    positive caught by any pass still fails closed, and the
    merge-preserving pass keeps catching the keyword-splitting case
    unchanged.
    """
    out: list[str] = []
    buffer: list[str] = []
    preserved_attrs: list[str] = []
    in_tag = False
    length = len(text)
    for i, char in enumerate(text):
        if char == "<":
            if in_tag:
                # A "<" seen while already buffering a span ends that
                # span: flush its buffered text verbatim (an embedded
                # "<" inside an unquoted attribute value, e.g.
                # "<img alt=x<fixes&#35;123>", would otherwise let this
                # "<" open a fresh, attribute-free pseudo-tag that
                # silently discards the directive). Append a separator
                # so a trailing word character in the flushed span
                # cannot merge with a word character that follows (e.g.
                # "<img alt=x<b>fixes&#35;123>"). Fall through so
                # this "<" is re-evaluated as a possible new tag start:
                # a genuine separator tag immediately following the
                # flushed text (e.g. the "<b>" in
                # "<img alt=fixes<b>#123>") is still recognized and
                # stripped, keeping a keyword and reference that
                # straddle it adjacent in the rendered text.
                out.extend(buffer)
                out.append(" ")
                buffer = []
                in_tag = False
            next_char = text[i + 1] if i + 1 < length else ""
            if next_char.isascii() and (next_char.isalpha() or next_char in "/!"):
                in_tag = True
                buffer = [char]
            else:
                out.append(char)
        elif char == ">":
            if in_tag:
                in_tag = False
                tag_str = "".join(buffer)
                if not tag_str.startswith("<!--"):
                    tag_preserved: list[str] = []
                    tag_seen: set[str] = set()
                    for match in _QUOTED_ATTR_VALUE.finditer(tag_str):
                        val = (
                            match.group(1)
                            if match.group(1) is not None
                            else match.group(2)
                        )
                        if val and val not in tag_seen:
                            tag_seen.add(val)
                            tag_preserved.append(val)
                    for match in _ATTR_VALUE.finditer(tag_str):
                        val = (
                            match.group(1)
                            if match.group(1) is not None
                            else (
                                match.group(2)
                                if match.group(2) is not None
                                else match.group(3)
                            )
                        )
                        if val and val not in tag_seen:
                            tag_seen.add(val)
                            tag_preserved.append(val)
                    # A tag span containing an entity reference (e.g.
                    # "<fixes&#35;123>" or "<fixes&#35;123 href=w>") must
                    # not be discarded whole: preserve the content so
                    # entity-encoded directives remain visible even when
                    # sibling attribute assignments are present.
                    if "&" in tag_str and tag_str[1:] not in tag_seen:
                        tag_seen.add(tag_str[1:])
                        tag_preserved.append(tag_str[1:])
                    preserved_attrs.extend(tag_preserved)
                buffer = []
                if separate_tags:
                    out.append(" ")
            else:
                out.append(char)
        elif in_tag:
            buffer.append(char)
        else:
            out.append(char)
    if in_tag:
        out.extend(buffer)
    if preserved_attrs:
        out.append("\n.\n")
        out.append("\n.\n".join(preserved_attrs))
    return "".join(out)


def _render_text(text: str, *, separate_tags: bool = False) -> str:
    """Return an approximate rendering of *text* for the rendered passes.

    Markdown inline links become their link text, ``<url>`` autolinks
    become the bare URL, HTML tags and comments are removed, HTML
    entities are unescaped, and emphasis and code punctuation is
    dropped. Applied to the normalized text; the result is normalized
    again so unescaped Unicode spaces are handled by the same wide
    match. *separate_tags* is forwarded to ``_strip_tags``: see its
    docstring for the boundary-preserving pass this enables.
    """
    rendered = _normalize_text(text)
    rendered = _INLINE_LINK.sub(r"\1", rendered)
    rendered = _AUTOLINK.sub(r"\1", rendered)
    rendered = _strip_tags(rendered, separate_tags=separate_tags)
    rendered = html.unescape(rendered)
    rendered = rendered.translate(str.maketrans("", "", "*_~`"))
    return _normalize_text(rendered)


def find_violations(text: str, field: str) -> list[str]:
    """Return one violation per closing reference in *text*.

    Matches the raw normalized text, the merge-preserving rendered
    approximation, and a boundary-preserving rendered approximation
    (see ``_strip_tags``'s ``separate_tags`` parameter), and returns
    each distinct violation once. *field* names the field in each
    violation, for example ``PR title`` or ``commit message 1``. The
    matched text is reported as found in the scanned variant.
    """
    violations: list[str] = []
    seen: set[str] = set()
    for variant in (
        _normalize_text(text),
        _render_text(text),
        _render_text(text, separate_tags=True),
    ):
        for match in _CLOSING_PATTERN.finditer(variant):
            violation = f"{field} contains closing reference {match.group(0)!r}"
            if violation not in seen:
                seen.add(violation)
                violations.append(violation)
    return violations


def check_references(
    title: str = "",
    body: str = "",
    commits: Sequence[str] = (),
) -> CheckResult:
    """Check the title, body, and commit messages for closing references."""
    violations: list[str] = []
    violations.extend(find_violations(title, "PR title"))
    violations.extend(find_violations(body, "PR body"))
    for index, commit in enumerate(commits, start=1):
        violations.extend(find_violations(commit, f"commit message {index}"))
    return CheckResult(violations=tuple(violations))
