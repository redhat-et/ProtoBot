#!/usr/bin/env python3
"""Fail if a Markdown file links to a relative path that does not exist.

Used as the ``check-markdown-links`` local pre-commit hook. PR #996
(ADR-0004 Removal R2) renamed ``docs/vision.md`` to ``Vision.md`` and
``docs/architecture.md`` to ``Architecture.md`` and broke relative
links in more than ten documentation, skill, and harness files. None of
the offline gate (``.pre-commit-config.yaml``) or CI's
``.github/pre-commit-ci.yaml`` validated relative link targets against
the filesystem, so the breakage was invisible to both and was instead
discovered piecemeal across eight review rounds over two days (issue
#1074).

This check parses each Markdown file for inline link destinations
(``[text](relative/path.md)`` or ``[text](relative/path.md#anchor)``)
and CommonMark link reference definitions (``[label]: relative/path.md``,
used by a separate ``[text][label]`` reference-style link elsewhere in
the document), skips a destination that is an in-page anchor only
(``#section``) or uses an external URI scheme (``https:``, ``mailto:``,
and similarly any ``scheme:`` prefix -- a superset of the
``http:``/``https:``/``mailto:``/``ftp:`` schemes named in issue #1074,
since none of those are relative filesystem paths either), resolves the
remaining destination relative to the *source* file's own directory,
and reports a violation when the resolved path does not exist on disk.
A destination rooted at the repository (a leading ``/``) is out of
scope -- issue #1074 asks only for "relative link destinations"
resolved "relative to the source document's directory" -- and is
skipped rather than guessed at. Issue #1134 added link reference
definition parsing after three such definitions in
``docs/architecture/source-control-manager.md`` were left broken by a
file rename and went undetected by this check's original inline-only
scope.

Fenced code blocks (both backtick and tilde fences) are masked via
``scripts/markdown_fence.py``'s ``fenced_code_mask``, shared with
``scripts/check_adr_amendments.py``,
``scripts/check_validator_spec_parity.py``,
``scripts/check_markdown_atx_headings.py``, and
``scripts/check_markdown_line_length.py``, so an example link quoted
inside a fence is not mistaken for a live, checkable link. An inline
code span (one or more backticks wrapping text on one line, e.g. a
literal ``[text](url)`` notation example) is also masked per line via
``_strip_inline_code_spans``: ``docs/decisions/0005-commit-hook-framework.md``
and similar documents quote Markdown link syntax as a literal notation
example inside a code span, and without masking it that example is
indistinguishable from a live link pointing at a nonexistent file named
``url``. The masking matches a run of backticks, non-greedily consumes
everything up to the next run of exactly the same length, and does not
implement CommonMark's full code-span grammar (for example, a span
using padding spaces to include a literal backtick, or one spanning
multiple lines, is not specially handled).

The repository-wide scan helpers (``find_repo_markdown_files`` and
``relative_posix_path``) live in ``scripts/markdown_scan.py``, shared
with ``scripts/check_markdown_atx_headings.py``,
``scripts/check_markdown_line_length.py``, and
``scripts/check_markdown_emphasis_style.py``. Both shared helpers are
imported inside function bodies rather than at module scope, mirroring
those checkers' deferred imports, so the import resolves whether this
module is run directly or reached as ``scripts.check_markdown_links`` by
its test file; ``scripts/check_gate_invariant.py``'s ``HELPER_CONSUMERS``
declares this module a consumer of both shared helpers.

This check does not verify that an in-page heading anchor
(``file.md#section``) actually exists in the target file -- only that
the file itself exists. It also does not parse HTML ``<a href='...'>``
tags; only inline links and images (``[text](target)`` /
``![alt](target)``) and link reference definitions (``[label]:
target``) are checked. A reference-style link's usage site
(``[text][label]``) itself has no destination to check -- only its
separate ``[label]: target`` definition line does. An unwrapped
destination containing a literal space is unsupported per CommonMark
(which requires ``<...>`` wrapping or percent-encoding): for an inline
link, it is truncated at the first space; for a link reference
definition, it is treated as a non-definition (skipped), preventing
false positives on bracket-colon prose.

``docs/decisions/`` is excluded from the default repository-wide scan
by ``_DEFAULT_EXCLUDE``, beyond the vendored and agent paths this
repository's other Markdown gate checks already exclude. Every record
under ``docs/decisions/`` is Accepted or Superseded (ADR-0005, the
``specification-hierarchy`` skill's Rule 5), making its body text an
immutable historical record: a relative link broken by a later,
unrelated rename elsewhere in the repository -- this check's own
motivating case, issue #1074 -- cannot be corrected in place, only
noted in an appended dated amendment block that leaves the original
broken link untouched. Scanning the directory by default would make
this hook permanently fail against content it has no authority to
fix. An explicit path under ``docs/decisions/`` passed on the command
line is still checked.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parent.parent

# An inline Markdown link or image: '[text](destination)' or
# '![alt](destination)'. Mirrors the level of rigor other checks in this
# repository use for inline link syntax (see
# scripts/check_markdown_line_length.py's ``_SOLE_LINK_LINE``): link text
# is not expected to contain an unescaped ']', and the destination is not
# expected to contain an unescaped ')'.
_MARKDOWN_LINK = re.compile(r"!?\[[^\]]*\]\(([^)]*)\)")

# A CommonMark link reference definition: '[label]: destination', optionally
# followed by a title, at the start of a line (with up to the three leading
# spaces of indentation CommonMark permits). Labels starting with '^' are
# excluded so footnote definitions ('[^1]: ...') are never mistaken for link
# reference definitions. The destination is captured: either angle-bracket-
# wrapped ('<...>') or a non-whitespace token not starting with title
# delimiters ('"', "'", '(') or '<'. Any trailing content must be an optional
# title ('"..."', "'...'", or '(...)') followed only by optional whitespace,
# preventing false positives on glossary- or prose-style '[label]: text' lines.
_REFERENCE_LINK_DEF = re.compile(
    r"^[ ]{0,3}\[(?!\^)[^\]]+\]:\s*"
    r"(<[^>\r\n]+>|[^<\"'()\s\r\n]\S*)"
    r"(?:\s+(?:\"[^\"]*\"|'[^'\r\n]*'|\([^)\r\n]*\)))?\s*$"
)

# A single-line inline code span: a run of one or more backticks, then
# any text that does not itself contain that exact backtick run, then
# the same backtick run again. Used to mask a literal Markdown-syntax
# example (for example, `` `[text](url)` ``) so it is not mistaken for a
# live link.
_INLINE_CODE_SPAN = re.compile(r"(`+)(?:(?!\1).)+?\1")

# Any URI scheme prefix (RFC 3986): a letter, followed by letters, digits,
# '+', '.', or '-', followed by ':'. A relative filesystem path never
# matches this -- a POSIX path component cannot contain ':' before its
# first '/' the way a scheme does -- so this is a safe, general stand-in
# for the http:/https:/mailto:/ftp: schemes issue #1074 names explicitly.
_URI_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")

# Paths excluded from repository-wide Markdown scans, matching the
# ``exclude:`` pattern registered in ``.pre-commit-config.yaml`` for this
# hook. ``docs/decisions/`` is additionally excluded (unlike this
# repository's other Markdown gate checks): every record there is an
# immutable Accepted or Superseded ADR (see the module docstring), so a
# relative link broken by an unrelated later rename cannot be corrected
# in place.
_DEFAULT_EXCLUDE = re.compile(
    r"^(\.agents/|\.claude/|\.github/pull_request_template\.md|validator/vendor/|tests/fixtures/markdownlint_parity/|docs/decisions/)"
)


def _strip_inline_code_spans(line: str) -> str:
    """Return *line* with each inline code span's contents blanked out.

    Replacing a matched span with spaces of the same length (rather than
    deleting it) keeps every other character's column position stable,
    which is not required here but matches the low-surprise convention
    of this repository's other masking helpers.
    """
    return _INLINE_CODE_SPAN.sub(lambda match: " " * len(match.group(0)), line)


def _extract_destination(raw: str) -> str:
    """Return the URL portion of a link destination, dropping any title.

    A destination may be wrapped in angle brackets (``<path with space.md>``)
    or followed by a quoted title (``path.md "Title"``); in either case only
    the URL itself is returned. An unwrapped destination containing a literal
    space is unsupported per CommonMark (which requires ``<...>`` wrapping or
    percent-encoding for paths with whitespace) and is truncated at the first
    space.
    """
    raw = raw.strip()
    if raw.startswith("<"):
        end = raw.find(">")
        return raw[1:end] if end != -1 else raw[1:]
    parts = raw.split(None, 1)
    return parts[0] if parts else ""


def _relative_target(destination: str) -> str | None:
    """Return the relative filesystem path *destination* points to, if any.

    Returns ``None`` for an empty destination, an in-page anchor-only
    link (``#section``), an external URI (any ``scheme:`` prefix), or a
    repository-root-relative path (a leading ``/``), none of which this
    check verifies.
    """
    if not destination or destination.startswith(("#", "/")):
        return None
    if _URI_SCHEME.match(destination):
        return None
    path_part = destination.split("#", 1)[0]
    if not path_part:
        return None
    return unquote(path_part)


def _record_if_broken(
    raw_destination: str,
    source_dir: Path,
    line_number: int,
    violations: list[tuple[int, str]],
) -> None:
    """Append ``(line_number, target)`` to *violations* if the target is missing.

    *raw_destination* is the unparsed text captured from either an inline
    link/image or a link reference definition; both forms share this one
    extract-resolve-check path.
    """
    destination = _extract_destination(raw_destination)
    target = _relative_target(destination)
    if target is None:
        return
    if not (source_dir / target).exists():
        violations.append((line_number, target))


def find_violations(text: str, source_path: Path) -> list[tuple[int, str]]:
    """Return ``(line_number, target)`` for each broken relative link.

    *source_path* is the Markdown file *text* was read from; a relative
    link target is resolved against ``source_path.parent``. Lines inside
    a fenced code block are skipped, and each remaining line has its
    inline code spans masked before the link and link-reference-definition
    patterns are matched.
    """
    try:
        from markdown_fence import fenced_code_mask
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.markdown_fence import fenced_code_mask

    lines = text.splitlines()
    fenced = fenced_code_mask(lines)
    source_dir = source_path.parent
    violations: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if fenced[index]:
            continue
        unspanned = _strip_inline_code_spans(line)
        for match in _MARKDOWN_LINK.finditer(unspanned):
            _record_if_broken(match.group(1), source_dir, index + 1, violations)
        reference_match = _REFERENCE_LINK_DEF.match(unspanned)
        if reference_match:
            _record_if_broken(
                reference_match.group(1), source_dir, index + 1, violations
            )
    return violations


def check(files: list[str] | None) -> int:
    """Return 0 when every relative link in *files* resolves to a real file.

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
        for line_number, target in find_violations(text, path):
            had_violation = True
            print(
                f"{rel_path}:{line_number}: relative link target "
                f"'{target}' does not exist.",
                file=sys.stderr,
            )

    if had_violation:
        return 1
    print(f"{len(targets)} Markdown file(s) OK.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check Markdown files for broken relative links."""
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
