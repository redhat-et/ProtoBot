#!/usr/bin/env python3
"""Verify the materialized coordinator harness against its recorded pin.

Appendix C ("Shared agent and standalone harness", docs/architecture.md)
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
import re
import sys
from pathlib import Path

_DIGEST_PREFIX = "sha256:"
_AGENTS_KEY_RE = re.compile(r"^agents:\s*(?:#.*)?$")
_LIST_ITEM_NAME_RE = re.compile(r"^ {4}- name:\s*(\S+)\s*$")
_ITEM_FIELD_RE = re.compile(r"^ {6}(\w[\w-]*):\s*(.*?)\s*$")
_TOP_LEVEL_RE = re.compile(r"^\S")


class HarnessDigestError(ValueError):
    """The config file or a harness file is malformed in a way that blocks verification."""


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
    """
    lines = config_text.splitlines()
    in_agents = False
    in_matching_item = False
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
            in_matching_item = item_match.group(1) == agent_name
            continue
        if not in_matching_item:
            continue
        field_match = _ITEM_FIELD_RE.match(line)
        if field_match is not None and field_match.group(1) == field:
            return _unquote_scalar(field_match.group(2))
    return None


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


def compute_harness_digest(repo_root: Path, relative_paths: list[str]) -> str:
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


def main(argv: list[str] | None = None) -> int:
    """Verify the coordinator harness digest and report the outcome on stdout.

    Prints exactly one of ``NO_AGENT``, ``NO_PIN``, ``MATCH``,
    ``MISMATCH:<recorded>:<computed>``, or ``MISSING_FILE:<message>``, and
    exits ``0`` for the first three (nothing to verify, or verified) and
    ``1`` for the last two (fail closed). If the config file cannot be read,
    reports the error on stderr and exits ``1``.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, required=True, help=".fullsend/config.yaml path"
    )
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--agent-name", required=True)
    parser.add_argument(
        "relative_paths",
        nargs="+",
        help="Harness files, repo-root-relative, POSIX style",
    )
    args = parser.parse_args(argv)

    try:
        config_text = args.config.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"ERROR: could not read {args.config}: {exc}", file=sys.stderr)
        return 1

    pin = read_agent_field(config_text, args.agent_name, "harness_digest")
    if pin is None:
        agent_registered = (
            read_agent_field(config_text, args.agent_name, "source") is not None
            or read_agent_field(config_text, args.agent_name, "runtime") is not None
        )
        print("NO_AGENT" if not agent_registered else "NO_PIN")
        return 0

    try:
        computed = compute_harness_digest(args.repo_root, args.relative_paths)
    except HarnessDigestError as exc:
        print(f"MISSING_FILE:{exc}")
        return 1

    if computed != pin:
        print(f"MISMATCH:{pin}:{computed}")
        return 1

    print("MATCH")
    return 0


if __name__ == "__main__":
    sys.exit(main())
