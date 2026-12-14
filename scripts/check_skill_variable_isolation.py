#!/usr/bin/env python3
"""Fail when a skill Markdown file leaks a shell variable across code blocks.

Used as the ``skill-variable-isolation`` local pre-commit hook, triggered on
``.agents/skills/**/*.md``. Coding agents and automated harnesses typically
execute each fenced ``bash`` code block as an independent subshell: a shell
variable assigned in one block does not survive into the next. A skill
author who writes a procedure across several fenced code blocks, assuming a
continuous shell session, produces a variable that reads empty the moment an
agent actually runs the blocks as separate tool calls.

Issue #763 traces this defect to pull request #719's ``rebase-pr`` skill:
during review, maintainer John Strunk identified that
``.agents/skills/rebase-pr/SKILL.md`` set ``expected_remote_head`` in its
"Prepare" code block and referenced it, unset, in its "Rebase" and "Push"
blocks, so ``git merge-base --is-ancestor ""`` failed with exit status 128 in
a typical isolated-subshell execution environment. ``fullsend-ai-review``
missed the defect across six review runs. The fix (commit ``ecaa471``)
persisted the value to a file under the Git directory and read it back in
each block that needed it, rather than relying on an in-memory shell
variable. This checker generalizes that review gap into a deterministic,
repeatable check so a future skill cannot reintroduce the same class of
defect undetected.

Detection scope and rules, per file:

* Only fenced code blocks whose info string begins with ``bash`` (for
  example ` ```bash `) are scanned. Other fences (``text``, ``json``, a bare
  ` ``` ` with no language, and so on) are ignored.
* A variable is "defined" in a block when the block assigns it with
  ``VAR=...``, ``VAR+=...``, ``export VAR=...``, ``declare ... VAR=...``, or
  ``local VAR=...`` (at the start of a line, in a ``case`` statement arm,
  or following a command separator like ``;``, ``&&``, ``||``, or ``&``),
  or binds it as a ``for VAR in ...`` loop variable or a ``read ... VAR...``
  target. A variable is "referenced" when the block contains ``$VAR`` or
  ``${VAR...}``.
* A reference to a variable that some *earlier* block in the same file
  defined is a violation, unless the *current* block also defines that
  variable (including by reading a persisted value back, e.g.
  ``VAR=$(cat ...)`` -- that line is itself a definition), the current
  block sources a file with ``source ...`` or ``. ...`` (see below), or
  the file declares shared shell state (see below).
* A variable in ``ALLOWLISTED_ENV_VARS`` (standard environment/harness
  variables such as ``HOME`` or ``GITHUB_TOKEN``) is never flagged: these are
  ordinarily inherited from the calling environment, not from a prior block.
* A variable that is only ever *referenced* in a file, and never assigned
  there via one of the patterns above, is not flagged: a skill may
  legitimately document a variable the caller (a human or an orchestrating
  skill) is expected to supply, e.g. ``: "${ISSUE_NUMBER:?set the issue
  number}"`` followed by ``$ISSUE_NUMBER``. This checker only catches a
  variable the file itself assigned and then silently depended on surviving
  into a later, independently executed block.
* A block containing a ``source <file>`` or ``. <file>`` statement is
  exempt entirely: sourcing a file the skill itself wrote (for example a
  small ``VAR=value`` snippet persisted by an earlier block) is another
  form of "persisted to disk and read back in", but this checker cannot
  statically know which variables the sourced file sets, so it trusts the
  explicit ``source``/``.`` statement and does not flag anything else in
  that block.
* A file that documents intentional same-shell execution (for example
  ``.agents/skills/issue-sync/references/issue-sync-commands.md``, which
  tells the agent "Run the lookup and mutation blocks in the same shell")
  declares that with the literal marker ``SAME_SHELL_MARKER`` (an HTML
  comment) anywhere in the file; its presence disables cross-block checking
  for the whole file. Use it sparingly -- it is an opt-out, not a style
  choice -- and only when every reader of the file is expected to run every
  block in one continuous shell invocation.

This does not attempt cross-file tracking: a reference file invoked from a
``SKILL.md`` (for example
``.agents/skills/upgrade-fullsend/references/cli-installation.md``) is
checked independently of the ``SKILL.md`` that links to it, because nothing
in a Markdown link enforces that the two files share a shell session.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

try:
    from markdown_fence import FENCE_OPEN, closes_fence, fence_opener
except ImportError:  # imported as ``scripts.<module>``
    from scripts.markdown_fence import FENCE_OPEN, closes_fence, fence_opener

REPO_ROOT = Path(__file__).resolve().parent.parent

# A Markdown file under .agents/skills/, including SKILL.md and any nested
# reference file (e.g. .agents/skills/<name>/references/*.md).
SKILL_MARKDOWN_PATTERN = re.compile(r"^\.agents/skills/.+\.md$")

# Opt-out marker: when present anywhere in a file's raw text, cross-block
# variable checking is skipped for that whole file. See the module
# docstring's note on same-shell declarations.
SAME_SHELL_MARKER = "<!-- skill-variable-isolation: same-shell -->"

# Standard environment and harness variables that are ordinarily inherited
# from the calling environment rather than assigned by a prior block in the
# same file. Referencing one of these is never flagged.
ALLOWLISTED_ENV_VARS = frozenset(
    {
        "HOME",
        "PATH",
        "USER",
        "LOGNAME",
        "SHELL",
        "TERM",
        "LANG",
        "LC_ALL",
        "PWD",
        "OLDPWD",
        "TMPDIR",
        "EDITOR",
        "PAGER",
        "HOSTNAME",
        "CI",
        "DEBUG",
        "IFS",
        "RANDOM",
        "SECONDS",
        "BASH",
        "BASH_VERSION",
        "UID",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_WORKSPACE",
        "GITHUB_REPOSITORY",
        "GITHUB_ACTOR",
        "GITHUB_OUTPUT",
        "GITHUB_ENV",
    }
)

# A variable assignment at the start of a line, in a case statement pattern
# arm, or following a command separator (;, &&, ||, or &), with an optional
# export/declare/local keyword. Matches VAR=..., VAR+=... (array/string
# append), export VAR=..., declare -A VAR=..., and local VAR=.... Also
# matches assignments in case arms like `pattern) VAR=...` and chained
# commands like `cmd; VAR=...`, `cmd && VAR=...`, `cmd || VAR=...`, or
# `cmd & VAR=...`. The negative lookahead on the trailing '=' rejects a
# comparison operator (VAR==...) so a `[[ ... == ... ]]` test is never
# mistaken for an assignment.
_ASSIGNMENT_RE = re.compile(
    r"(?:^|[;)]|&&|\|\||&)\s*(?:export\s+|declare\s+(?:-\w+\s+)*|local\s+)?"
    r"([A-Za-z_][A-Za-z0-9_]*)\+?=(?!=)",
    re.MULTILINE,
)

# Single-quoted strings ('...') and double-quoted strings ("..."), including
# escape sequences inside double quotes (\", \\). Used to mask quoted string
# contents before scanning for assignments so prose or command arguments
# containing ';' or ')' (e.g. `echo "(see docs) PR_NUMBER=123"`) are not
# mistaken for command separators or case-arm patterns.
_QUOTED_STR_RE = re.compile(
    r"(?:'[^']*'|\"(?:[^\"\\]|\\.)*\")",
    re.DOTALL,
)


def _mask_quoted_strings(text: str) -> str:
    """Mask contents of single- and double-quoted strings in *text*."""
    return _QUOTED_STR_RE.sub('""', text)


# A `for VAR in ...` loop header binds VAR for the rest of the block.
_FOR_LOOP_RE = re.compile(r"^\s*for\s+([A-Za-z_][A-Za-z0-9_]*)\s+in\b", re.MULTILINE)

# Flags accepted by Bash `read` that take an argument.
_READ_ARG_FLAGS = frozenset({"-p", "-n", "-N", "-d", "-t", "-u", "-i"})

# A `read` statement followed by argument tokens up to a command separator
# (;, &, |), redirect (<, >), or end of line.
_READ_COMMAND_RE = re.compile(r"\bread\s+([^;&|<>\n]*)")


def _extract_read_definitions(text: str) -> set[str]:
    """Return variable names bound by ``read`` commands in *text*."""
    names: set[str] = set()
    for match in _READ_COMMAND_RE.finditer(text):
        raw_args = match.group(1).strip()
        if not raw_args:
            continue
        tokens = raw_args.split()
        idx = 0
        end_of_options = False
        while idx < len(tokens):
            token = tokens[idx]
            idx += 1
            if token.startswith("#"):
                break
            if not end_of_options:
                if token == "--":
                    end_of_options = True
                    continue
                if token == "-a":
                    if idx < len(tokens):
                        target = tokens[idx]
                        idx += 1
                        if not target.startswith("#") and re.fullmatch(
                            r"[A-Za-z_][A-Za-z0-9_]*", target
                        ):
                            names.add(target)
                    continue
                if token.startswith("-a") and len(token) > 2:
                    target = token[2:]
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", target):
                        names.add(target)
                    continue
                if token in _READ_ARG_FLAGS:
                    idx += 1  # Skip the argument token
                    continue
                if (
                    any(token.startswith(flag) for flag in _READ_ARG_FLAGS)
                    and len(token) > 2
                ):
                    continue  # Attached argument like -n1 or -d:
                if token.startswith("-"):
                    continue  # Bare flag like -r, -s, -e
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token):
                names.add(token)
    return names


# A variable reference: $VAR or ${VAR...}. The optional `{` does not match a
# command substitution `$(...)`, since `(` is neither `{` nor a leading
# identifier character.
_REFERENCE_RE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")

# A `source <file>` or `. <file>` statement. When present, the block is
# trusted to have loaded whatever variables it needs from disk; see the
# module docstring.
_SOURCE_RE = re.compile(r"^\s*(?:source|\.)\s+\S", re.MULTILINE)

# A bare identifier inside a Bash arithmetic expression, e.g. the `COUNT` in
# `$((COUNT + 1))` or `(( COUNT > 0 ))`. Arithmetic contexts evaluate
# identifiers directly as variable names without a leading `$`, so this is
# matched separately from `_REFERENCE_RE` against the expression text that
# `_extract_arithmetic_expressions` pulls out of `$((...))`/`((...))`.
_ARITH_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# An assignment inside a Bash arithmetic expression, e.g. `COUNT = 5` or
# `COUNT += 1` in `(( COUNT = 5 ))`. Matches an identifier followed by an
# assignment operator (=, +=, -=, *=, /=, %=, <<=, >>=, &=, ^=, |=). The
# negative lookahead on '=' rejects comparison operators (==), while single
# < and > (and ! in !=) are excluded from the operator class so comparisons
# like <=, >=, and != are never mistaken for assignments.
_ARITH_ASSIGNMENT_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)\s*(?:[-+*/%&|^]|<<|>>)?=(?!=)"
)

# A unary increment or decrement mutation inside a Bash arithmetic
# expression, e.g. the `count` in `(( count++ ))`, `(( ++count ))`,
# `(( count-- ))`, or `(( --count ))`. Bash treats both prefix and postfix
# forms as mutating (and, for a previously unset variable, defining) the
# operand, the same as an `=`-style assignment, but `_ARITH_ASSIGNMENT_RE`
# requires a trailing `=` and never matches `++`/`--`. Postfix matches
# capture the identifier in group 1; prefix matches capture it in group 2.
_ARITH_UNARY_MUTATION_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:([A-Za-z_][A-Za-z0-9_]*)\s*(?:\+\+|--)"
    r"|(?:\+\+|--)\s*([A-Za-z_][A-Za-z0-9_]*))"
)

# Hexadecimal integer literals (0x..., 0X...) and based integer literals
# (base#digits, e.g. 16#1A or 2#1010) inside Bash arithmetic expressions.
# Plain decimal and octal literals contain only digits and need no masking
# because _ARITH_IDENTIFIER_RE only matches tokens beginning with a letter or
# underscore.
_NUMERIC_LITERAL_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:0[xX][0-9A-Fa-f]+|\d+#[0-9A-Za-z@_]+)"
)


def _mask_numeric_literals(expression: str) -> str:
    """Mask hex and based integer literals in *expression* with spaces."""
    return _NUMERIC_LITERAL_RE.sub(lambda m: " " * len(m.group(0)), expression)


def _mask_command_substitutions(expression: str) -> str:
    """Mask nested $(...) command substitutions in *expression* with spaces."""
    result = list(expression)
    length = len(expression)
    index = 0
    while index < length:
        if expression.startswith("$(", index) and not expression.startswith(
            "$((", index
        ):
            depth = 1
            cursor = index + 2
            while cursor < length and depth > 0:
                char = expression[cursor]
                if char == '"':
                    cursor += 1
                    while cursor < length:
                        if expression[cursor] == "\\":
                            cursor += 2
                        elif expression[cursor] == '"':
                            cursor += 1
                            break
                        else:
                            cursor += 1
                    continue
                if char == "'":
                    cursor += 1
                    while cursor < length:
                        if expression[cursor] == "'":
                            cursor += 1
                            break
                        cursor += 1
                    continue
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                cursor += 1
            if depth == 0:
                for i in range(index, cursor):
                    result[i] = " "
                index = cursor
                continue
        index += 1
    return "".join(result)


def _opens_standalone(s: str, i: int) -> bool:
    """Return True if the construct opening at ``i`` is standalone.

    A construct is standalone when its opening ``(`` is at start-of-line or
    follows whitespace; anything else (for example ``$(`` or a word-internal
    ``(``) continues the current word.
    """
    return i == 0 or s[i - 1] in " \t\n\r"


def _skip_comment(s: str, i: int, prev_close_standalone: bool = False) -> int:
    """Return the index after a comment starting at ``i``, or ``i + 1`` if not a comment.

    A ``#`` only opens a comment at the start of a word. When the previous
    character is ``)``, the boundary holds only if that ``)`` closed a
    standalone construct (its opening ``(`` at start-of-line or after
    whitespace). A ``)`` closing a word-internal ``$(...)`` command
    substitution or ``$((...))`` expansion does not end the word, so ``#``
    after it is not a comment.
    """
    if i == 0:
        boundary = True
    else:
        prev = s[i - 1]
        if prev == ")":
            boundary = prev_close_standalone
        else:
            boundary = prev in " \t\n\r;&|("
    if boundary:
        newline = s.find("\n", i)
        return len(s) if newline == -1 else newline + 1
    return i + 1


def _is_ansi_c_quote(s: str, i: int) -> bool:
    """Return True if the single quote at index ``i`` is preceded by an unescaped ``$``."""
    if i == 0 or s[i - 1] != "$":
        return False
    k = i - 2
    bs_count = 0
    while k >= 0 and s[k] == "\\":
        bs_count += 1
        k -= 1
    return bs_count % 2 == 0


def _skip_single_quote(s: str, i: int) -> int:
    """Return the index after a single-quoted string starting at ``i``."""
    if not _is_ansi_c_quote(s, i):
        end = s.find("'", i + 1)
        return len(s) if end == -1 else end + 1
    n = len(s)
    cursor = i + 1
    while cursor < n and s[cursor] != "'":
        if s[cursor] == "\\":
            cursor += 2
        else:
            cursor += 1
    return cursor + 1 if cursor < n else n


def _skip_quoted(s: str, cursor: int, quote: str) -> int:
    """Return the index after a quoted string starting at ``cursor``."""
    is_ansi = quote == "'" and _is_ansi_c_quote(s, cursor)
    n = len(s)
    cursor += 1
    while cursor < n and s[cursor] != quote:
        if (quote == '"' or is_ansi) and s[cursor] == "\\":
            cursor += 2
        else:
            cursor += 1
    return cursor + 1 if cursor < n else n


def _extract_arith_span(s: str, start: int, is_dollar: bool) -> tuple[str | None, int]:
    """Extract one arithmetic expression span, preserving internal quotes."""
    open_idx = start + (3 if is_dollar else 2)
    depth = 2
    cursor = open_idx
    n = len(s)
    while cursor < n and depth > 0:
        c = s[cursor]
        if c == "\\":
            cursor += 2
        elif c in ('"', "'"):
            cursor = _skip_quoted(s, cursor, c)
        elif c == "(":
            depth += 1
            cursor += 1
        elif c == ")":
            depth -= 1
            cursor += 1
        else:
            cursor += 1
    if depth == 0:
        return s[open_idx : cursor - 2], cursor
    return None, open_idx


def _append_arith_span(
    expressions: list[str], s: str, start: int, is_dollar: bool
) -> int:
    """Extract the arithmetic span at ``start``; record it; return the next index."""
    expr, next_i = _extract_arith_span(s, start, is_dollar=is_dollar)
    if expr is not None:
        expressions.append(expr)
    return next_i


def _pop_close_standalone(close_stack: list[bool]) -> bool:
    """Pop the standalone-ness of the innermost open paren, or False if unmatched."""
    return close_stack.pop() if close_stack else False


def _extract_command_substitution(s: str, start: int) -> tuple[str | None, int]:
    """Extract the contents and end index of a ``$(...)`` command substitution."""
    depth = 1
    cursor = start + 2
    n = len(s)
    while cursor < n and depth > 0:
        c = s[cursor]
        if c == "\\":
            cursor += 2
        elif c in ('"', "'"):
            cursor = _skip_quoted(s, cursor, c)
        elif c == "(":
            depth += 1
            cursor += 1
        elif c == ")":
            depth -= 1
            cursor += 1
        else:
            cursor += 1
    if depth == 0:
        return s[start + 2 : cursor - 1], cursor
    return None, start + 2


def _scan_double_quote(s: str, i: int, expressions: list[str]) -> int:
    """Scan a double-quoted string, collecting inner arithmetic expressions."""
    cursor = i + 1
    n = len(s)
    while cursor < n:
        if s[cursor] == "\\":
            cursor += 2
        elif s[cursor] == '"':
            break
        elif s.startswith("$((", cursor):
            expr, next_cursor = _extract_arith_span(s, cursor, is_dollar=True)
            if expr is not None:
                expressions.append(expr)
            cursor = next_cursor
        elif s.startswith("$(", cursor):
            cmd, next_cursor = _extract_command_substitution(s, cursor)
            if cmd is not None:
                expressions.extend(_extract_arithmetic_expressions(cmd))
            cursor = next_cursor
        else:
            cursor += 1
    return cursor + 1


def _extract_arithmetic_expressions(s: str) -> list[str]:
    """Return the inner expression text of each arithmetic construct.

    Matches both ``$(( ... ))`` arithmetic expansions and standalone
    ``(( ... ))`` arithmetic commands (e.g. ``(( RETRIES > 3 ))``); a
    ``let "..."`` arithmetic command is not covered. This distinguishes
    the matched constructs from a plain ``$( ... )`` command substitution,
    which opens with only one paren after the ``$``. Parentheses inside
    the expression itself (for example grouping, as in
    ``$(( (a + b) * c ))``) are balanced by hand, since a fixed-width regex
    cannot match arbitrarily nested parens; a Bash arithmetic expression
    is always internally balanced, so the two literal closing parens that
    end the construct are always adjacent.

    Quoted substrings inside arithmetic spans (e.g. ``$(( "COUNT" + 1 ))``
    or ``(( "${#NAME}" > 3 ))``) are preserved, while comments and quotes
    outside arithmetic are ignored.
    """
    expressions: list[str] = []
    i = 0
    n = len(s)
    # Tracks standalone-ness of each unconsumed ``(`` so that a matching
    # ``)`` followed by ``#`` can be recognised as a comment boundary only
    # in standalone contexts (see ``_skip_comment``).
    close_stack: list[bool] = []
    prev_close_standalone = False
    while i < n:
        if s[i] == "'":
            i = _skip_single_quote(s, i)
            prev_close_standalone = False
        elif s[i] == '"':
            i = _scan_double_quote(s, i, expressions)
            prev_close_standalone = False
        elif s[i] == "#":
            i = _skip_comment(s, i, prev_close_standalone)
            prev_close_standalone = False
        elif s.startswith("$((", i):
            i = _append_arith_span(expressions, s, i, is_dollar=True)
            # A ``$(( ... ))`` expansion is word-internal.
            prev_close_standalone = False
        elif s.startswith("((", i) and not (i > 0 and s[i - 1] == "$"):
            standalone = _opens_standalone(s, i)
            i = _append_arith_span(expressions, s, i, is_dollar=False)
            prev_close_standalone = standalone
        elif s[i] == "(":
            close_stack.append(_opens_standalone(s, i))
            prev_close_standalone = False
            i += 1
        elif s[i] == ")":
            prev_close_standalone = _pop_close_standalone(close_stack)
            i += 1
        else:
            i += 1
            prev_close_standalone = False
    return expressions


def _arithmetic_references(block_text: str) -> set[str]:
    """Return variable names referenced via bare identifiers in arithmetic.

    Covers ``$((...))`` arithmetic expansions and ``((...))`` arithmetic
    commands, where Bash evaluates identifiers as variable names without a
    leading ``$`` (e.g. ``TOTAL=$((COUNT + STEP))`` or
    ``(( RETRIES > 3 ))``). Integer literals (decimal, octal, hex like
    ``0x1A``, and based like ``16#1A``) never match. Nested ``$(...)``
    command substitutions are masked so words inside them are not mistaken
    for bare arithmetic variable references. An identifier immediately
    followed by ``(`` is skipped, since that shape is a function call rather
    than a variable reference.
    """
    names: set[str] = set()
    for expression in _extract_arithmetic_expressions(block_text):
        cleaned = _mask_command_substitutions(expression)
        cleaned = _mask_numeric_literals(cleaned)
        for match in _ARITH_IDENTIFIER_RE.finditer(cleaned):
            if cleaned[match.end() : match.end() + 1] == "(":
                continue
            names.add(match.group(0))
    return names


def _arithmetic_definitions(block_text: str) -> set[str]:
    """Return variable names assigned inside arithmetic constructs.

    Covers ``(( VAR = ... ))`` and compound arithmetic assignments
    (e.g. ``(( COUNT += 1 ))``, ``$(( TOTAL = A + B ))``), consistent with
    plain variable assignments, plus unary increment/decrement mutations
    (e.g. ``(( count++ ))``, ``(( ++count ))``, ``(( count-- ))``,
    ``(( --count ))``), which mutate (and, for a previously unset
    variable, define) the operand the same as an ``=``-style assignment.
    """
    names: set[str] = set()
    for expression in _extract_arithmetic_expressions(block_text):
        cleaned = _mask_command_substitutions(expression)
        cleaned = _mask_numeric_literals(cleaned)
        for match in _ARITH_ASSIGNMENT_RE.finditer(cleaned):
            names.add(match.group(1))
        for match in _ARITH_UNARY_MUTATION_RE.finditer(cleaned):
            names.add(match.group(1) or match.group(2))
    return names


def _local_definitions(block_text: str) -> set[str]:
    """Return variable names *block_text* defines (assignments, loops, reads, arithmetic)."""
    masked = _mask_quoted_strings(block_text)
    names = {match.group(1) for match in _ASSIGNMENT_RE.finditer(masked)}
    names.update(match.group(1) for match in _FOR_LOOP_RE.finditer(masked))
    names.update(_extract_read_definitions(masked))
    names.update(_arithmetic_definitions(masked))
    return names


def _references(block_text: str) -> set[str]:
    """Return variable names *block_text* references.

    Covers ``$VAR``/``${VAR}`` references and bare identifiers inside
    ``$((...))`` arithmetic expansions or ``((...))`` arithmetic commands.
    """
    names = {match.group(1) for match in _REFERENCE_RE.finditer(block_text)}
    names.update(_arithmetic_references(block_text))
    return names


def extract_bash_blocks(lines: list[str]) -> list[tuple[int, list[str]]]:
    """Return ``(start_line_number, block_lines)`` for each fenced bash block.

    *start_line_number* is 1-indexed and refers to the line immediately
    following the opening fence, for use in diagnostics. Only fences whose
    info string begins with ``bash`` (case-insensitively) are returned;
    other fenced blocks are skipped entirely.
    """
    blocks: list[tuple[int, list[str]]] = []
    index = 0
    total = len(lines)
    while index < total:
        opened = fence_opener(lines[index])
        if opened is None:
            index += 1
            continue
        fence_char, fence_len = opened
        matched = FENCE_OPEN.match(lines[index])
        assert matched is not None
        info = lines[index][matched.end() :].strip()
        is_bash = (
            bool(re.match(r"bash\b", info, re.IGNORECASE)) or info.lower() == "bash"
        )
        start_line = index + 2  # 1-indexed line after the opening fence
        index += 1
        block_lines: list[str] = []
        while index < total and not closes_fence(lines[index], fence_char, fence_len):
            block_lines.append(lines[index])
            index += 1
        if is_bash:
            blocks.append((start_line, block_lines))
        index += 1  # skip the closing fence line (or EOF)
    return blocks


def check_skill_markdown(text: str) -> list[str]:
    """Return cross-block variable-leak violation messages for *text*.

    See the module docstring for the detection rules.
    """
    if SAME_SHELL_MARKER in text:
        return []

    lines = text.splitlines()
    blocks = extract_bash_blocks(lines)

    # Maps a variable name to the 1-indexed line number of the earliest
    # block that defined it, for use in the diagnostic message.
    known_vars: dict[str, int] = {}
    violations: list[str] = []

    for start_line, block_lines in blocks:
        block_text = "\n".join(block_lines)
        local_defs = _local_definitions(block_text)
        referenced = _references(block_text)
        sources_state = _SOURCE_RE.search(block_text) is not None

        if not sources_state:
            for var in sorted(referenced):
                if var in ALLOWLISTED_ENV_VARS:
                    continue
                if var in local_defs:
                    continue
                if var in known_vars:
                    violations.append(
                        f"line {start_line}: bash block references '{var}', which "
                        f"was defined in an earlier code block (line {known_vars[var]}) "
                        "but is not redefined in this block; each fenced code block "
                        "runs as an independent subshell, so this variable reads "
                        "empty unless it is redefined here or persisted to disk "
                        "(e.g. via a file under the Git directory) and read back"
                    )

        for var in local_defs:
            known_vars.setdefault(var, start_line)

    return violations


def _relative_posix_path(path_str: str) -> str:
    """Return *path_str* as a posix path relative to ``REPO_ROOT`` if possible."""
    path = Path(path_str)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(REPO_ROOT)
        except ValueError:
            return Path(path_str).as_posix()
    return path.as_posix()


def _matches_skill_markdown(rel_path: str) -> bool:
    return SKILL_MARKDOWN_PATTERN.match(rel_path) is not None


def discover_skill_markdown_files(files: list[str] | None) -> list[Path]:
    """Return the skill Markdown paths to check.

    With explicit *files*, only entries matching ``SKILL_MARKDOWN_PATTERN``
    are kept; everything else (a non-skill file passed by a caller invoking
    every check script uniformly) is silently ignored. With no files, every
    ``.agents/skills/**/*.md`` in the repository is checked.
    """
    if files:
        return [
            path
            for path in (Path(entry) for entry in files)
            if _matches_skill_markdown(_relative_posix_path(str(path)))
        ]
    return sorted((REPO_ROOT / ".agents" / "skills").rglob("*.md"))


def check(files: list[str] | None) -> int:
    """Return 0 when every targeted skill Markdown file has no leaked variable."""
    targets = discover_skill_markdown_files(files)
    if not targets:
        print("No .agents/skills/**/*.md files to check.")
        return 0

    violations: dict[str, list[str]] = {}
    for path in targets:
        rel_path = _relative_posix_path(str(path))
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            violations[rel_path] = [f"cannot read file: {error}"]
            continue
        errors = check_skill_markdown(text)
        if errors:
            violations[rel_path] = errors

    if not violations:
        print(f"{len(targets)} skill Markdown file(s) OK.")
        return 0
    for rel_path in sorted(violations):
        for message in violations[rel_path]:
            print(f"ERROR: {rel_path}: {message}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check skill Markdown files for variable leaks."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help=(
            "Skill Markdown files to check (paths relative to the "
            "repository root); non-matching paths are ignored. With no "
            "arguments, every .agents/skills/**/*.md file is checked."
        ),
    )
    args = parser.parse_args(argv)
    return check(args.files if args.files else None)


if __name__ == "__main__":
    sys.exit(main())
