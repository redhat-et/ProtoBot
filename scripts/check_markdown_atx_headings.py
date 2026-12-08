#!/usr/bin/env python3
"""Fail if a Markdown line starts with an unescaped bare ``#`` (MD018).

Used as the ``check-markdown-atx-headings`` local pre-commit hook.
CommonMark treats a run of 1-6 ``#`` at the start of a line (allowing up
to three leading spaces) immediately followed by a non-space, non-``#``
character as an invalid ATX heading. markdownlint's
``MD018/no-missing-space-atx`` rule catches the same failure mode, but
its regex anchors at column 0.
Hard-wrapping prose to a line-length limit frequently lands a bare issue
or PR reference such as ``#687`` at the start of a wrapped line, which
trips this rule.

This recurred twice on ``docs/decisions/0005-commit-hook-framework.md``:
PR #746 (line 1219, ``#380's``) and PR #782 (line 1344, ``#687``). Under
ADR-0005, ``markdownlint-cli2`` lives in ``.github/pre-commit-ci.yaml``
(not the offline gate, ``.pre-commit-config.yaml``) because it needs
Node.js and a remote git clone that cannot run in a network-isolated
sandbox. That left the offline gate with no Markdown syntax validation,
so a sandboxed coding agent had no deterministic way to catch this
mistake before pushing: ``pre-commit run --files`` passed cleanly
(the hook that would have caught it is CI-only) and
``scripts/lint.py --files`` failed on the same hook's network clone
instead of reporting the real defect. This check closes that gap with a
standard-library-only, offline equivalent for exactly this failure mode
(see issue #801).

Fenced code blocks (both ``` ``` `` and ``~~~``) are masked via
``scripts/markdown_fence.py``'s ``fenced_code_mask``, shared with
``scripts/check_adr_amendments.py`` and
``scripts/check_validator_spec_parity.py``, so an example line such as
``#687`` quoted inside a fence is not mistaken for a live heading
violation. An indented code block (four or more leading spaces) is
excluded by the same column-1..3 rule CommonMark uses for ATX headings,
so no separate masking is needed for it.

Unlike markdownlint's MD018, which also ignores lines inside ``htmlFlow``
and ``mathFlow`` blocks (micromark block types), this check does not mask
those blocks: a line such as ``#687`` inside an HTML block (``<div>`` …
``</div>``) or a ``$$`` math block is flagged here while markdownlint
stays silent. Masking them would require an HTML/math block parser well
beyond this check's scope; wrap such lines in backticks or reword them.

Known differences from markdownlint beyond the HTML/math blocks:
markdownlint's MD018 anchors at column 0 and exempts lines ending with
a ``#`` run (``#123 #``), while this check allows up to three leading
spaces and has no trailing-``#`` exemption. Separately, markdownlint's
unanchored ``^#+[^# \t]`` match flags headings of seven or more ``#``
characters; this check caps the run at six (see ``_BARE_HASH_LINE``).
The shapes where this check and markdownlint agree are pinned by the
fixture corpus in ``tests/fixtures/markdownlint_parity/`` and
``scripts/test_markdown_gate_parity.py`` (issue #884); the corpus
deliberately excludes the divergent shapes above.

This check does not implement the rest of CommonMark's ATX heading
grammar or markdownlint's other rules -- it only targets the MD018
pattern that has caused repeated CI failures for coding agents.

The repository-wide scan helpers (``find_repo_markdown_files`` and
``relative_posix_path``) live in ``scripts/markdown_scan.py``, shared
with ``scripts/check_markdown_line_length.py``. They are imported inside
function bodies rather than at module scope, mirroring the deferred
``markdown_fence`` import in ``find_violations``;
``scripts/check_gate_invariant.py``'s ``HELPER_CONSUMERS`` declares this
module a consumer of the shared helpers.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# A run of 1-6 '#' at column 1 (up to three leading spaces, matching
# CommonMark's ATX heading indentation allowance) immediately followed by
# a non-whitespace, non-'#' character. A valid ATX heading has a space (or
# end of line) after the '#' run; this pattern only matches the invalid
# "missing space" form that markdownlint reports as MD018. Seven or more
# hashes are not an ATX heading in CommonMark, so the run is capped at
# six; note markdownlint's MD018 regex (``^#+[^# \t]``) also flags seven or
# more hashes directly followed by a non-space character (``#######text``),
# which this check does not.
_BARE_HASH_LINE = re.compile(r"^ {0,3}#{1,6}[^ \t\n\r#]")

# Paths excluded from repository-wide Markdown scans, matching the
# ``exclude:`` pattern registered in ``.pre-commit-config.yaml``. The
# parity fixture corpus under ``tests/fixtures/markdownlint_parity/`` is
# intentionally non-compliant and is excluded here as well.
# ``.github/markdownlint-cli2.yaml`` does not ignore it; the parity
# oracle (``scripts/test_markdown_gate_parity.py``) must lint it.
_DEFAULT_EXCLUDE = re.compile(
    r"^(\.agents/|\.claude/|\.github/pull_request_template\.md|validator/vendor/|tests/fixtures/markdownlint_parity/)"
)


def find_violations(text: str) -> list[tuple[int, str]]:
    """Return ``(line_number, line_text)`` for each MD018-triggering line.

    Lines inside a fenced code block (CommonMark backtick or tilde
    fences, via ``fenced_code_mask``) are skipped.

    The ``markdown_fence`` import is deferred to this function body (rather
    than module scope) because a bare import of it does not resolve when this
    module is reached as ``scripts.<name>`` by a sibling test file; deferring
    it lets the import resolve via the entry script's base directory instead
    (mirrors ``scripts/check_validator_spec_parity.py``'s
    ``_unfenced_matches``). This is not an attempt to hide the import from
    ``scripts/check_gate_invariant.py``'s scanner, which inspects a reached
    file's imports at every nesting depth, not only module scope.
    """
    try:
        from markdown_fence import fenced_code_mask
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.markdown_fence import fenced_code_mask

    lines = text.splitlines()
    fenced = fenced_code_mask(lines)
    violations: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if fenced[index]:
            continue
        if _BARE_HASH_LINE.match(line):
            violations.append((index + 1, line))
    return violations


def check(files: list[str] | None) -> int:
    """Return 0 when none of *files* contain an MD018-triggering line.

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
        for line_number, _line in find_violations(text):
            had_violation = True
            print(
                f"{rel_path}:{line_number}: line starts with '#' followed by "
                "non-whitespace (MD018). If referencing an issue or PR, wrap "
                "in backticks (e.g. `#687`) or reword the line.",
                file=sys.stderr,
            )

    if had_violation:
        return 1
    print(f"{len(targets)} Markdown file(s) OK.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check Markdown files for bare ATX headings."""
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
