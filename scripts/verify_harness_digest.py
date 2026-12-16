#!/usr/bin/env python3
"""Verify the materialized coordinator harness against its recorded pin.

Appendix C ("Shared agent and standalone harness", Architecture.md)
describes the coordinator harness -- the harness YAML, the agent
definition, and the pre/post scripts -- as a shared, versioned resource
that lives in the ProtoBot repository; a prototype repository that adopts
it "records the digest of the harness version it runs" in its
``.fullsend/config.yaml`` agent registration, and "the trusted preflight
verifies that the materialized files match the recorded digest before
anything trusted executes".

ProtoBot is the harness's origin, not a prototype pinning someone else's
copy, so there is nothing to verify until a ``harness_digest`` field is
actually present on the registered ``protobot-coordinator`` agent entry --
the same "nothing pinned to verify" treatment
``scripts/check_harness_integrity.py`` already gives an approved standalone
harness that omits ``base``. The agent is not registered yet either
(tracked by issue #366); until it is, and until a maintainer opts into a
digest pin, this check is a documented no-op (``NO_AGENT`` / ``NO_PIN``),
not a failure. Once a pin is present, every file in the harness file set
must exist and match, or this fails closed (``MISMATCH`` / ``MISSING_FILE``)
-- the materialized tree is treated as tampered or incompletely
materialized, never as "close enough".

Passing ``--update`` re-pins a stale or missing digest in place of failing
closed: it computes the current digest and writes it into the registered
agent's ``harness_digest`` field in ``--config``, preserving the file's
other lines, indentation, and comments. This lets a harness file change
and its digest re-pin land in the same commit, instead of a follow-up
"re-pin coordinator harness digest" chore commit once the gate fails.
``--update`` never edits a config it cannot safely parse (an unregistered
agent, or an unparseable existing pin) -- those cases still fail closed
exactly as they do without ``--update``.

The digest format is this script's own, documented here because nothing
upstream defines one for a repository verifying its own harness:
``sha256:<hex>`` over the UTF-8 string formed by joining, for each file
path in the caller-supplied order, the line ``"<path>:<sha256 of file
bytes>\\n"``; the path is a POSIX-style path relative to the repository
root, so this digest reproduces identically across checkouts. Hashing an
explicit index of per-file digests, rather than concatenating file
contents directly, keeps truncation/insertion of a whole file from being
absorbable into a neighboring file's bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

_DIGEST_PREFIX = "sha256:"
# The only shape compute_harness_digest ever produces: a single
# whitespace-free token starting with _DIGEST_PREFIX. See
# _require_harness_digest_shape for why other shapes must fail closed.
_HARNESS_DIGEST_SHAPE_RE = re.compile(rf"^{re.escape(_DIGEST_PREFIX)}\S+$")
_AGENTS_KEY_RE = re.compile(r"^agents:\s*(?:#.*)?$")
_LIST_ITEM_NAME_RE = re.compile(r"^ {4}- name:\s*(\S+)\s*$")
_ITEM_FIELD_RE = re.compile(r"^ {6}(\w[\w-]*):\s*(.*?)\s*$")
_TOP_LEVEL_RE = re.compile(r"^\S")

# ProtoBot's own coordinator harness: this script's single operational
# target (see module docstring). Defaulting --config, --repo-root,
# --agent-name, and relative_paths to these values lets a bare
# ``verify_harness_digest.py`` or ``verify_harness_digest.py --update``
# invocation verify or re-pin the coordinator harness without requiring
# every argument to be spelled out (issue #1155); explicit arguments
# still override these defaults for any other target.
#
# ``_REPO_ROOT`` anchors to this script's own location rather than the
# caller's working directory (issue #1177): invoking this script with
# no arguments from outside the repository root (for example, a CI
# step that ``cd``s elsewhere first) must still resolve ProtoBot's own
# ``.fullsend/config.yaml`` and harness files, not fail with a
# missing-file error that depends on where the caller happened to be.
_REPO_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_CONFIG_PATH = _REPO_ROOT / ".fullsend/config.yaml"
_DEFAULT_REPO_ROOT = _REPO_ROOT
_DEFAULT_AGENT_NAME = "protobot-coordinator"
DEFAULT_COORDINATOR_PATHS = (
    ".fullsend/harness/protobot-coordinator.yaml",
    ".fullsend/agents/protobot-coordinator.md",
    ".fullsend/scripts/pre-protobot-coordinator.sh",
    ".fullsend/scripts/post-protobot-coordinator.sh",
)


class HarnessDigestError(ValueError):
    """The config file or a harness file is malformed in a way that blocks verification."""


def _require_harness_digest_shape(agent_name: str, field: str, val: str) -> None:
    """Raise ``HarnessDigestError`` if *field* is ``harness_digest`` and *val* is malformed.

    A valid ``harness_digest`` value is a single whitespace-free token
    matching ``_HARNESS_DIGEST_SHAPE_RE`` -- the only shape
    ``compute_harness_digest`` ever produces. A block scalar indicator
    (``harness_digest: |``) or a multi-token value (``harness_digest: stale
    pin``) parses as a non-empty scalar but is not a valid digest, so it
    must fail closed here rather than being compared (and never matching)
    or partially rewritten by ``--update``.
    """
    if field == "harness_digest" and not _HARNESS_DIGEST_SHAPE_RE.match(val):
        raise HarnessDigestError(
            f"agent '{agent_name}' has a malformed harness_digest pin: {val!r}"
        )


def _strip_inline_comment(raw_value: str) -> str:
    """Strip an inline comment (' #...') from *raw_value* when outside quotes."""
    value = raw_value.strip()
    if not value:
        return ""
    if value[0] in ('"', "'"):
        quote = value[0]
        end = value.find(quote, 1)
        if end != -1:
            rest = value[end + 1 :].strip()
            if rest.startswith("#") or not rest:
                return value[: end + 1]
    comment_idx = value.find(" #")
    if comment_idx != -1:
        return value[:comment_idx].strip()
    if value.startswith("#"):
        return ""
    return value


def read_agent_field(config_text: str, agent_name: str, field: str) -> str | None:
    """Return *field*'s scalar value for the named entry in a config's ``agents:`` list.

    Returns ``None`` when the top-level ``agents:`` key is absent, no list
    item has that ``name``, or the item has no such field. This is a
    narrow, line-based reader matching the fixed indentation
    ``.fullsend/config.yaml`` already uses (a top-level ``agents:`` key, each
    item introduced by a 4-space-indented ``- name: <value>`` line, and its
    other fields 6-space indented) -- the same deliberately narrow style
    ``scripts/generate_evidence_report.py`` uses for requirement
    frontmatter, rather than taking on a YAML dependency for one field.

    When *field* is ``"name"``, returns *agent_name* if a matching entry is
    found. If *field* is ``"harness_digest"`` and a ``harness_digest:`` key is
    present in the entry but cannot be parsed as a scalar, raises
    ``HarnessDigestError`` so callers fail closed rather than treating an
    unparseable pin as absent. The same applies when the value parses as a
    scalar but does not have the shape ``compute_harness_digest`` produces
    (a single ``sha256:``-prefixed token) -- for example a block scalar
    indicator (``harness_digest: |``) or a multi-token value
    (``harness_digest: stale pin``). Treating these as parsed-but-wrong
    rather than unparseable would let ``--update`` rewrite only part of the
    line, leaving a merged or trailing fragment behind.
    """
    lines = config_text.splitlines()
    in_agents = False
    in_matching_item = False
    saw_harness_digest_key = False
    for line in lines:
        if _AGENTS_KEY_RE.match(line):
            in_agents = True
            continue
        if not in_agents:
            continue
        if _TOP_LEVEL_RE.match(line):
            # Dedent back to another top-level key ends the agents list.
            break
        item_match = _LIST_ITEM_NAME_RE.match(line)
        if item_match is not None:
            if in_matching_item:
                break
            in_matching_item = item_match.group(1) == agent_name
            if in_matching_item and field == "name":
                return agent_name
            continue
        if not in_matching_item:
            continue
        if re.match(r"^ {1,4}- ", line):
            # Dedented list item starts next agent
            break
        if re.search(r"^\s*harness_digest\s*:", line):
            saw_harness_digest_key = True
        field_match = _ITEM_FIELD_RE.match(line)
        if field_match is not None and field_match.group(1) == field:
            raw_val = _strip_inline_comment(field_match.group(2))
            val = _unquote_scalar(raw_val)
            if not val:
                raise HarnessDigestError(
                    f"agent '{agent_name}' has an empty {field} value"
                )
            _require_harness_digest_shape(agent_name, field, val)
            return val

    if in_matching_item and field == "harness_digest" and saw_harness_digest_key:
        raise HarnessDigestError(
            f"agent '{agent_name}' has an unparseable harness_digest pin"
        )
    return None


def has_agent(config_text: str, agent_name: str) -> bool:
    """Return whether *agent_name* is registered in the config's ``agents:`` list."""
    return read_agent_field(config_text, agent_name, "name") is not None


def _unquote_scalar(value: str) -> str:
    """Strip one layer of matching single or double quotes from *value*.

    ``.fullsend/config.yaml`` quotes some scalars (for example
    ``version: "1"``) and leaves others bare; this reader accepts both so a
    quoted ``harness_digest: "sha256:..."`` compares equal to the unquoted
    digest this script computes.
    """
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1]
    return value


def file_sha256(path: Path) -> str:
    """Return the lowercase hex SHA-256 digest of *path*'s bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compute_harness_digest(repo_root: Path, relative_paths: Sequence[str]) -> str:
    """Return the ``sha256:<hex>`` aggregate digest over *relative_paths*.

    Raises ``HarnessDigestError`` naming the first missing or unreadable
    file, in the order given, so the caller can fail closed without
    guessing which file was altered or removed.
    """
    lines = []
    for relative_path in relative_paths:
        path = repo_root / relative_path
        try:
            digest = file_sha256(path)
        except OSError as exc:
            raise HarnessDigestError(
                f"harness file is missing or unreadable: {relative_path} ({exc})"
            ) from exc
        lines.append(f"{relative_path}:{digest}\n")
    aggregate = hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()
    return f"{_DIGEST_PREFIX}{aggregate}"


_NO_PIN_PLACEHOLDER = "NO_PIN"
_HARNESS_DIGEST_FIELD_RE = re.compile(
    r"^( {6}harness_digest:\s*)(\"[^\"]*\"|'[^']*'|\S+)(.*)$"
)


def _quote_like(original_value: str, new_value: str) -> str:
    """Wrap *new_value* in the same quote character *original_value* uses, if any."""
    if (
        len(original_value) >= 2
        and original_value[0] == original_value[-1]
        and original_value[0] in ('"', "'")
    ):
        quote = original_value[0]
        return f"{quote}{new_value}{quote}"
    return new_value


def _is_entry_boundary(line: str) -> bool:
    """Return whether *line* starts a new top-level key or ``agents:`` item.

    Used to find where one agent entry's field block ends: a dedent back
    to a top-level key, another 4-space-indented ``- name:`` item, or any
    other dedented list bullet all end the current entry.
    """
    return (
        _TOP_LEVEL_RE.match(line) is not None
        or _LIST_ITEM_NAME_RE.match(line) is not None
        or re.match(r"^ {1,4}- ", line) is not None
    )


def _find_agent_entry_bounds(
    lines: list[str], agent_name: str
) -> tuple[int | None, int]:
    """Return the ``(start, end)`` line-index bounds of *agent_name*'s block.

    *start* is the index of its ``- name:`` line; *end* is the exclusive
    index where the entry's fields stop -- the next list item, a dedented
    line, or end of file. Returns ``(None, len(lines))`` if *agent_name* is
    not registered. Mirrors ``read_agent_field``'s traversal so the two
    agree on where one entry ends and the next begins.
    """
    in_agents = False
    start_index: int | None = None
    for index, line in enumerate(lines):
        if _AGENTS_KEY_RE.match(line):
            in_agents = True
            continue
        if not in_agents:
            continue
        if start_index is None:
            item_match = _LIST_ITEM_NAME_RE.match(line)
            if item_match is not None and item_match.group(1) == agent_name:
                start_index = index
            elif _TOP_LEVEL_RE.match(line):
                break
            continue
        if _is_entry_boundary(line):
            return start_index, index
    return start_index, len(lines)


def _write_atomic(target_path: Path, content: str) -> None:
    """Write *content* to *target_path* atomically via a temporary file."""
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=target_path.parent,
        prefix=f".{target_path.name}.",
        delete=False,
    ) as temp_file:
        temp_path = Path(temp_file.name)
        temp_file.write(content)
    try:
        if target_path.exists():
            try:
                os.chmod(temp_path, target_path.stat().st_mode)
            except OSError:
                pass
        os.replace(temp_path, target_path)
    except BaseException:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise


def update_agent_harness_digest(
    config_path: Path, agent_name: str, new_digest: str
) -> str | None:
    """Rewrite *agent_name*'s ``harness_digest`` in *config_path* to *new_digest*.

    Replaces an existing ``harness_digest:`` line's value in place --
    keeping its quoting style, indentation, and any trailing inline
    comment -- or appends a new quoted ``harness_digest:`` line at the end
    of the agent's field block when none is present. Every other line in
    the file, including comments and other agents' entries, is written
    back unchanged.

    Returns the prior digest value, or ``None`` if the field was absent.
    Raises ``HarnessDigestError`` if *agent_name* is not registered in the
    config's ``agents:`` list.
    """
    original_text = config_path.read_text(encoding="utf-8")
    ends_with_newline = original_text.endswith("\n")
    lines = original_text.splitlines()

    start_index, end_index = _find_agent_entry_bounds(lines, agent_name)
    if start_index is None:
        raise HarnessDigestError(f"agent '{agent_name}' is not registered")

    previous_digest: str | None = None
    digest_line_index: int | None = None
    for index in range(start_index, end_index):
        if _HARNESS_DIGEST_FIELD_RE.match(lines[index]) is not None:
            digest_line_index = index
            break

    if digest_line_index is not None:
        field_match = _HARNESS_DIGEST_FIELD_RE.match(lines[digest_line_index])
        assert field_match is not None  # found by the loop above
        prefix, old_value, suffix = field_match.groups()
        previous_digest = _unquote_scalar(old_value)
        lines[digest_line_index] = (
            f"{prefix}{_quote_like(old_value, new_digest)}{suffix}"
        )
    else:
        lines.insert(end_index, f'      harness_digest: "{new_digest}"')

    new_text = "\n".join(lines)
    if ends_with_newline:
        new_text += "\n"
    _write_atomic(config_path, new_text)
    return previous_digest


def _build_parser() -> argparse.ArgumentParser:
    """Return the argument parser for `main`.

    ``--config``, ``--repo-root``, and ``--agent-name`` default to
    ProtoBot's own ``protobot-coordinator`` harness -- this script's
    single operational target -- so a bare invocation (or ``--update``
    alone) verifies or re-pins that harness without requiring every
    argument spelled out. ``relative_paths`` defaults to the standard
    coordinator harness file set when ``--agent-name`` is left at its
    default; omitting positional paths with a non-default agent name is
    an argument error (exit code 2). Passing any of these explicitly
    overrides its default for a different target.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=_DEFAULT_CONFIG_PATH,
        help=f".fullsend/config.yaml path (default: {_DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=_DEFAULT_REPO_ROOT,
        help=f"default: {_DEFAULT_REPO_ROOT}",
    )
    parser.add_argument(
        "--agent-name",
        default=_DEFAULT_AGENT_NAME,
        help=f"default: {_DEFAULT_AGENT_NAME}",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help=(
            "Rewrite the agent's harness_digest in --config to match the "
            "computed digest, instead of only verifying it"
        ),
    )
    parser.add_argument(
        "relative_paths",
        nargs="*",
        default=None,
        help=(
            "Harness files, repo-root-relative, POSIX style "
            f"(default: the standard coordinator harness file set when "
            f"--agent-name is {_DEFAULT_AGENT_NAME!r}; required otherwise, "
            "exiting 2 if omitted)"
        ),
    )
    return parser


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse *argv* with `_build_parser`, filling in the default harness paths.

    An empty or absent ``relative_paths`` positional falls back to
    ``DEFAULT_COORDINATOR_PATHS`` only when ``--agent-name`` is also left
    at its default (``protobot-coordinator``) -- a bare invocation then
    targets ProtoBot's own coordinator harness. Omitting positional paths
    with a non-default ``--agent-name`` is an argument error instead of
    silently computing the coordinator's digest and attributing it to a
    different agent (issue #1177): the two arguments are independent and
    must not couple to each other's defaults.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.relative_paths:
        if args.agent_name != _DEFAULT_AGENT_NAME:
            parser.error(
                "relative_paths required when --agent-name is not "
                f"{_DEFAULT_AGENT_NAME!r}"
            )
        args.relative_paths = list(DEFAULT_COORDINATOR_PATHS)
    return args


def main(argv: list[str] | None = None) -> int:
    """Verify, or with ``--update`` re-pin, the coordinator harness digest.

    Without ``--update``, prints exactly one of ``NO_AGENT``, ``NO_PIN``,
    ``MATCH``, ``MISMATCH:<recorded>:<computed>``, or
    ``MISSING_FILE:<message>``, and exits ``0`` for the first three
    (nothing to verify, or verified) and ``1`` for the last two (fail
    closed).

    With ``--update``, a stale or missing pin is rewritten in ``--config``
    in place: prints ``UPDATED:<old>:<new>`` (``<old>`` is ``NO_PIN`` when
    no pin was previously recorded) and exits ``0``. An already-matching
    pin still prints ``MATCH`` and exits ``0`` -- ``--update`` makes no
    write when there is nothing to update. ``NO_AGENT``, ``MISSING_FILE``,
    and an unparseable existing pin are unaffected by ``--update``: there
    is no safe entry to write into, so the output and exit code match the
    non-update behavior.

    If the config file cannot be read, reports the error on stderr and
    exits ``1``.

    ``--config``, ``--repo-root``, and ``--agent-name`` default to
    ProtoBot's own ``protobot-coordinator`` harness -- this script's
    single operational target -- so a bare invocation (or ``--update``
    alone) verifies or re-pins that harness without requiring every
    argument spelled out. ``relative_paths`` defaults to the standard
    coordinator harness file set when ``--agent-name`` is left at its
    default; omitting positional paths with a non-default agent name is
    an argument error (exit code 2). Passing any of these explicitly
    overrides its default for a different target.
    """
    args = _parse_args(argv)

    try:
        config_text = args.config.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"ERROR: could not read {args.config}: {exc}", file=sys.stderr)
        return 1

    if not has_agent(config_text, args.agent_name):
        print("NO_AGENT")
        return 0

    try:
        pin = read_agent_field(config_text, args.agent_name, "harness_digest")
    except HarnessDigestError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if pin is None and not args.update:
        print("NO_PIN")
        return 0

    try:
        computed = compute_harness_digest(args.repo_root, args.relative_paths)
    except HarnessDigestError as exc:
        print(f"MISSING_FILE:{exc}")
        return 1

    if pin == computed:
        print("MATCH")
        return 0

    if not args.update:
        print(f"MISMATCH:{pin}:{computed}")
        return 1

    update_agent_harness_digest(args.config, args.agent_name, computed)
    old = pin if pin is not None else _NO_PIN_PLACEHOLDER
    print(f"UPDATED:{old}:{computed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
