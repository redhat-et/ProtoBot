#!/usr/bin/env python3
"""Validate pinned Fullsend harness URLs and optionally verify their hashes.

By default this checks local ``.fullsend/harness/*.yaml`` and
``.fullsend/harness/*.yml`` entries without network access. Pass ``--online``
to fetch each pinned raw file and compare its exact response bytes with the
recorded SHA-256 digest, or ``--online-if-ci`` to do so only when ``CI=true``.

When a harness file sets ``REVIEW_PROTECTED_PATHS`` (mandatory for
``.fullsend/harness/review.yaml``), this also validates that the configured
path list covers every Specification- and Process-class path from
``validator/internal/taxonomy/taxonomy.go`` (the shared taxonomy; see
ADR-0004), plus the assistant-harness roots and governance files that
taxonomy does not yet classify, and that it never lists an Implementation-
class directory such as ``scripts/``.

Paths in ``REVIEW_PROTECTED_PATHS`` must match the exact strings defined
in the taxonomy and ``ADDITIONAL_REQUIRED_PROTECTED_PATHS`` (including
trailing slashes for directory prefixes, without leading ``./`` or stray
whitespace).

An approved standalone harness file (matching Appendix C "Shared agent and
standalone harness", Architecture.md, e.g. ``protobot-coordinator.yaml``)
may omit the top-level ``base`` key entirely: it declares ``agent``, ``role``,
and the rest of its configuration directly instead of composing it from a
pinned base. Such a file has no pinned content to verify, so it skips the
base pin fetch, but it must explicitly declare ``privilege_levels`` with
``pre_script: read``, ``runtime: read``, and ``post_script: write``. All other
harness files require an explicit top-level ``base`` entry.

An approved standalone harness has no pinned base to verify, so the offline
check has nothing to verify and makes no network call. With ``--online``,
the pinned ``fullsend-ai/agents`` release is the source of truth, not
upstream ``DefaultSandboxImage``: the standalone harness's ``image:`` digest
is compared against the ``image:`` declared by the upstream
``harness/<role>.yaml`` at the tag pinned in its ``policy:`` URL, and the
``policy:`` URL's ``#sha256=`` fragment is checked against the SHA-256 of
the upstream ``policies/base.yaml`` at that tag.

This module also validates that every local ``agent:``, ``pre_script:``,
``post_script:``, and non-URL ``policy:`` top-level reference resolves to a
file that exists under ``.fullsend/`` (issue #721): Fullsend's harness
loader resolves these the same way at run time, so a typo here would
otherwise pass every offline gate check and fail only when ``fullsend
lint``/``fullsend run`` later runs ``ValidateFilesExist``. A duplicate
top-level declaration of one of these fields is diagnosed instead of
silently keeping the first value, and a reference is rejected before its
filesystem existence is probed if it is an absolute path or escapes
``.fullsend/`` via ``../`` traversal (issue #851).

For standalone (no-``base``) harness files, this module also validates that
every non-optional ``host_files[].src`` reference without ``${VAR}`` expansion
resolves to a file that exists under ``.fullsend/`` (issue #961): standalone
harnesses have no upstream base to compose against, so their relative host
files resolve locally, and an absent file fails sandbox initialization before
inference starts. Entries with ``optional: true``, ``${VAR}`` runner
expansion, absolute paths, or paths escaping ``.fullsend/`` are handled
accordingly.

This module also validates that the standalone coordinator harness
(``protobot-coordinator.yaml``) declares all three ADR-0006 Scoped WIF
credential-transport entries in ``host_files``: ``env/gcp-vertex.env``,
``${GOOGLE_APPLICATION_CREDENTIALS}``, and ``${GCP_OIDC_TOKEN_FILE}``
(issue #964). The division of responsibility between the two host-files
checks is explicit: ``check_standalone_host_files`` covers the absent-file
shape (issue #961, where ``env/gcp-vertex.env`` was absent from disk);
``check_coordinator_wif_host_files`` covers the missing-declaration shape
(issue #937, where ``host_files`` was omitted entirely). This check fails
closed when any of the three required ``src`` values is missing, independent
of entry order or other entries present.

This module also validates every ``.fullsend/agents/*.md`` repository-owned
agent definition (issue #748): each file must begin with YAML frontmatter
declaring non-empty ``name``, ``description``, and ``tools`` keys, so a
missing ``tools`` declaration can never silently fall back to the runtime's
full default tool set. When a harness's top-level ``agent:`` field names the
file and that harness declares ``privilege_levels.runtime: read``, ``tools``
must omit ``bash`` and ``edit`` and contain only tools on the read-runtime
allowlist (``read``, ``write``, ``grep``, ``find``, ``ls``); ``write`` alone
is not a mutation tool here, it is the one capability a read-runtime agent
needs to stage its structured output document.

When a harness overlay does not set its own script fields, the inherited base
script applies, but the harness's ``#sha256=`` fragment covers only the
composed YAML, not that separate script file (issue #646). This module
requires a fresh ``.fullsend/lock.yaml`` entry pinning each inherited
``pre_script``/``post_script``, top-level and overlay ``validation_loop.script``,
and overlay/forge script field, mirroring the pins fullsend's own
``checkLockedHash`` enforces at run time. With ``--online``, the checker reads
the pinned base YAML to use its declared script paths instead of guessing them.
Offline mode enforces lock freshness and top-level ``pre_script``/
``post_script`` coverage; ``--online`` additionally requires every
base-declared validation-loop, overlay, and forge script pin.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import http.client
import json
import posixpath
import re
import sys
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from time import monotonic
from typing import NamedTuple

try:
    import yaml
except ImportError:  # pragma: no cover - PyYAML is a declared hook dependency
    yaml = None

try:
    from frontmatter import split_frontmatter
except ImportError:  # imported as ``scripts.<module>``
    from scripts.frontmatter import split_frontmatter

REPO_ROOT = Path(__file__).resolve().parent.parent
HARNESS_DIRECTORY = Path(".fullsend") / "harness"
AGENT_DIRECTORY = Path(".fullsend") / "agents"
LOCK_FILE_PATH = Path(".fullsend") / "lock.yaml"
# Base script fields a harness overlay can inherit from its pinned base
# instead of setting locally. Mirrors the field names fullsend's own
# resolveBaseScripts records in lock.yaml (internal/harness/compose.go).
INHERITABLE_SCRIPT_FIELDS = ("pre_script", "post_script")
LOCK_FILE_VERSION = 1
TAXONOMY_RELATIVE_PATH = Path("validator") / "internal" / "taxonomy" / "taxonomy.go"
NETWORK_TIMEOUT_SECONDS = 10
NETWORK_READ_DEADLINE_SECONDS = 30
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
RESPONSE_READ_CHUNK_BYTES = 64 * 1024
_SCRIPT_DEPENDENCY_FIELD = re.compile(
    r"^(?:pre_script|post_script|validation_loop\.script|"
    r"forge\.[A-Za-z0-9_-]+\.(?:pre_script|post_script|validation_loop\.script)|"
    r"overlays\[\d+\]\.(?:pre_script|post_script|validation_loop\.script))$"
)

# Assistant-harness roots and governance files that ``REVIEW_PROTECTED_PATHS``
# must cover but that ``validator/internal/taxonomy/taxonomy.go`` does not yet
# classify (issue #689 scope note 1). Keep taxonomy.go the single source of
# truth for Specification- and Process-class paths; only list paths here that
# taxonomy.go does not cover, so this set cannot drift from it.
#
# Note: "CODEOWNERS" (like ".gitattributes") is required as a forward-looking,
# defense-in-depth root-path requirement independent of the file's current
# location at .github/CODEOWNERS. The real repository CODEOWNERS file lives at
# .github/CODEOWNERS, which is covered by the .github/ Process prefix from
# taxonomy.go (cross-referenced by test_codeowners_location_tracked in
# scripts/test_check_harness_integrity.py). Requiring bare "CODEOWNERS" in
# ADDITIONAL_REQUIRED_PROTECTED_PATHS ensures that if CODEOWNERS is ever moved
# to or duplicated at the repository root, it remains protected per repository
# governance policy without requiring a harness update.
#
# Note on string matching: entries in REVIEW_PROTECTED_PATHS are matched
# against taxonomy paths and ADDITIONAL_REQUIRED_PROTECTED_PATHS by exact
# string equality. Directory prefixes must include the trailing slash (e.g.
# ".cursor/", not ".cursor") and omit leading "./".
ADDITIONAL_REQUIRED_PROTECTED_PATHS = frozenset(
    {
        ".cursor/",
        ".pi/",
        ".codex/",
        "CODEOWNERS",
        ".gitattributes",
        ".pre-commit-config.yaml",
    }
)

# Implementation-class directories that must never appear in
# REVIEW_PROTECTED_PATHS: protecting them would block routine PRs from
# automated review instead of guarding Specification-class documents.
DISALLOWED_PROTECTED_PATHS = frozenset({"scripts/", "validator/", "tests/"})

# Variables in taxonomy.go whose string literals make up the Specification-
# and Process-class path taxonomy (see taxonomy.Classify). Each must be declared
# as an individual top-level 'var <name> = ...{' declaration in taxonomy.go.
_TAXONOMY_SET_NAMES = (
    "specificationExact",
    "specificationPrefixes",
    "processExact",
    "processPrefixes",
)

_BASE_KEY_CANDIDATE = re.compile(r"^(?P<key>base|\"base\"|'base')(?=[: \t]|$)")
_BASE_ENTRY = re.compile(r"base:[ \t]*(?P<value>.*)")
_PINNED_BASE_URL = re.compile(
    r"https://raw\.githubusercontent\.com/fullsend-ai/agents/"
    r"v[0-9]+\.[0-9]+\.[0-9]+"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?/"
    r"(?P<path>[^?#]+)#sha256=(?P<sha256>[0-9a-f]{64})"
)
_PINNED_DEP_URL = re.compile(
    r"https://raw\.githubusercontent\.com/fullsend-ai/agents/"
    r"v[0-9]+\.[0-9]+\.[0-9]+"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?/"
    r"(?P<path>[^?#]+)"
)
_SAFE_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")
_LOCK_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_STANDALONE_IMAGE_LINE = re.compile(r"^image:[ \t]*(?P<value>.*)$")
_STANDALONE_POLICY_LINE = re.compile(r"^policy:[ \t]*(?P<value>.*)$")
_STANDALONE_ROLE_LINE = re.compile(r"^role:[ \t]*(?P<value>.*)$")
_POLICY_TAG = re.compile(
    r"https://raw\.githubusercontent\.com/fullsend-ai/agents/"
    r"(?P<tag>v[0-9]+\.[0-9]+\.[0-9]+"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)/"
    r"policies/base\.yaml#sha256=(?P<sha256>[0-9a-f]{64})"
)

_REVIEW_HARNESS_BASENAMES = frozenset({"review.yaml", "review.yml"})
_STANDALONE_HARNESS_BASENAMES = frozenset(
    {"protobot-coordinator.yaml", "protobot-coordinator.yml"}
)
_PRIVILEGE_LEVELS_KEY = "privilege_levels"
_PRIVILEGE_LEVELS_LINE = re.compile(r"^privilege_levels:[ \t]*(?P<rest>.*)$")
_REQUIRED_COORDINATOR_PRIVILEGE_LEVELS = {
    "pre_script": "read",
    "runtime": "read",
    "post_script": "write",
}
# The three Scoped WIF credential-transport host_files[].src values ADR-0006
# (docs/decisions/0006-coordinator-inference-credential-boundary.md) requires
# the standalone coordinator harness to declare (issue #964): the static
# Vertex AI environment template, the host-side GCP service-account
# credential, and the short-lived GitHub-issued OIDC token for the WIF
# provider audience.
_REQUIRED_COORDINATOR_WIF_HOST_FILE_SOURCES = (
    "env/gcp-vertex.env",
    "${GOOGLE_APPLICATION_CREDENTIALS}",
    "${GCP_OIDC_TOKEN_FILE}",
)
# YAML scalars that represent booleans or nulls without type coercion.
_YAML_FALSY_SCALARS = frozenset({"false", "null", "~", "none", "no", "off"})
# The only privilege_levels.runtime values the gate recognizes. A runtime
# value is stripped and lowercased before comparison, so non-canonical
# case (e.g. "Read") normalizes to a recognized value; unrecognized
# strings, typos, and YAML falsy literals fail closed instead of silently
# bypassing tool restrictions.
_VALID_RUNTIME_PRIVILEGE_LEVELS = frozenset({"read", "write"})
_AGENT_FIELD_LINE = re.compile(r"^agent:[ \t]*(?P<rest>.*)$")
# Quoted-scalar line patterns shared by every top-level scalar-field parser
# (`_parse_top_level_scalar_fields`). A quote match stops at the first
# unescaped matching quote, so a literal `#` inside the quotes is part of
# `val` instead of being mistaken for a comment marker (issue #851).
_DOUBLE_QUOTED_SCALAR_LINE = re.compile(r'^"(?P<val>(?:[^"\\]|\\.)*)"(?P<trailing>.*)$')
_SINGLE_QUOTED_SCALAR_LINE = re.compile(r"^'(?P<val>(?:[^']|'')*)'(?P<trailing>.*)$")
# Top-level scalar fields that may name a file relative to `.fullsend/`
# instead of composing it from a pinned base (issue #721). `policy:` only
# counts here when its value is not a `http://`/`https://` URL -- a remote
# pinned policy is verified elsewhere (e.g. check_standalone_sandbox_pin).
_LOCAL_FILE_REFERENCE_FIELDS = ("agent", "pre_script", "post_script", "policy")
_AGENT_FRONTMATTER_REQUIRED_KEYS = ("name", "description", "tools")
# Mutation tools that a `privilege_levels.runtime: read` agent must never
# declare (issue #748, revising the originally proposed blanket rule after
# the coordinator agent's `tools: Read, Write` declaration showed a bare
# "no mutation tools" rule rejects the write-only output capability a
# read-runtime agent legitimately needs).
_AGENT_READ_RUNTIME_DISALLOWED_TOOLS = frozenset({"bash", "edit"})
# The complete set of tools a `privilege_levels.runtime: read` agent may
# declare. `write` is allowed (not just omitted) so a read-runtime agent can
# stage its single structured output document; nothing here grants
# repository, issue, or pull request mutation, which only the trusted
# post-script can perform.
_AGENT_READ_RUNTIME_ALLOWED_TOOLS = frozenset({"read", "write", "grep", "find", "ls"})
_REVIEW_PROTECTED_PATHS_KEY = "REVIEW_PROTECTED_PATHS"
_REVIEW_PROTECTED_PATHS_LINE = re.compile(
    r"^[ \t]*REVIEW_PROTECTED_PATHS:[ \t]*(?P<rest>.*)$"
)
_TOP_LEVEL_KEY = re.compile(r"^(?P<key>[A-Za-z0-9_-]+):[ \t]*(?:#.*)?$")
_MAPPING_KEY = re.compile(r"^(?P<indent>[ \t]+)(?P<key>[A-Za-z0-9_-]+):[ \t]*(?:#.*)?$")
_YAML_ANCHOR_VALUE = re.compile(r"^&(?P<anchor>[A-Za-z0-9_-]+)[ \t]+(?P<value>.*)$")
_YAML_ALIAS_VALUE = re.compile(r"^\*(?P<alias>[A-Za-z0-9_-]+)[ \t]*(?:#.*)?$")
_ENV_VAR_LINE = re.compile(
    r"^[ ]+(?P<key>[A-Za-z0-9_-]+):(?:[ \t]+(?P<value>.*)|[ \t]*(?:#.*)?)$"
)


class HarnessIntegrityError(ValueError):
    """A harness file declares a base that is not one safe, pinned base URL."""


class LockFileError(ValueError):
    """.fullsend/lock.yaml exists but cannot be read, parsed, or used."""


class _ResponseTooLargeError(ValueError):
    """A pinned base response exceeds the configured size limit."""


class _ResponseReadDeadlineError(TimeoutError):
    """Reading a pinned base response exceeded its total deadline."""


class _UnexpectedRedirectError(ValueError):
    """A redirect was rejected or the final response URL did not match."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject redirects before urllib can request their target URLs."""

    def redirect_request(
        self,
        request: urllib.request.Request,
        response: object,
        code: int,
        message: str,
        headers: object,
        new_url: str,
    ) -> urllib.request.Request | None:
        """Stop urllib from creating a request for a redirected URL."""
        raise _UnexpectedRedirectError(
            "redirect rejected while fetching pinned base URL"
        )


@dataclass(frozen=True)
class PinnedBase:
    fetch_url: str
    expected_sha256: str
    base_path: str = ""


@dataclass(frozen=True)
class HarnessLockCoverage:
    """Lock state captured while validating one harness overlay."""

    diagnostics: list[str]
    pinned_base: PinnedBase | None = None
    inherited: tuple[str, ...] = ()
    locked_by_field: dict[str, dict] = dataclass_field(default_factory=dict)


@dataclass(frozen=True)
class PinnedBaseFetch:
    """Verified bytes for one pinned base, or its fetch diagnostics."""

    content: bytes | None
    diagnostics: list[str]


def parse_pinned_base(value: str) -> PinnedBase:
    """Parse the strict Fullsend raw URL form and reject unsafe paths."""
    match = _PINNED_BASE_URL.fullmatch(value)
    if match is None:
        raise HarnessIntegrityError(
            "base must be an HTTPS raw.githubusercontent.com/fullsend-ai/agents/"
            "vX.Y.Z[-prerelease][+build]/<path> URL with "
            "#sha256=<64 lowercase hexadecimal characters>"
        )

    path = match.group("path")
    segments = path.split("/")
    if any(
        segment in {"", ".", ".."} or _SAFE_PATH_SEGMENT.fullmatch(segment) is None
        for segment in segments
    ):
        raise HarnessIntegrityError("base URL contains an unsafe repository path")

    return PinnedBase(
        fetch_url=value[: value.rfind("#")],
        expected_sha256=match.group("sha256"),
        base_path=path,
    )


def _check_quoted_suffix(suffix: str) -> None:
    """Require only whitespace after a quoted base scalar."""
    if suffix.strip():
        raise HarnessIntegrityError("base value must be one YAML scalar")


def _decode_base_scalar(raw_value: str) -> str:
    """Decode a one-line, double-quoted YAML string without a YAML dependency."""
    value = raw_value.strip()
    if not value:
        raise HarnessIntegrityError("base entry has no value")

    if not value.startswith('"'):
        raise HarnessIntegrityError("base value must be double-quoted")

    try:
        decoded, end = json.JSONDecoder().raw_decode(value)
    except json.JSONDecodeError as error:
        raise HarnessIntegrityError("malformed double-quoted base value") from error
    if not isinstance(decoded, str):
        raise HarnessIntegrityError("base value must be a string")
    if not decoded.strip():
        raise HarnessIntegrityError("base entry has no value")
    if "\\" in value[:end]:
        raise HarnessIntegrityError("base URL must use literal characters")
    _check_quoted_suffix(value[end:])
    return decoded


def _parsed_yaml_has_base(content: str) -> bool | None:
    """Report whether parsed YAML has a ``base`` mapping key.

    Returns ``None`` when PyYAML is unavailable. The line parser below only
    recognizes the supported ``base: "<pinned-url>"`` form; this check catches
    equivalent YAML spellings such as an explicit ``? base`` key, flow style,
    or a merge key so they cannot silently bypass the standalone exemption.
    """
    if yaml is None:
        return None
    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError as error:
        raise HarnessIntegrityError(f"cannot parse harness YAML: {error}") from error
    return isinstance(data, dict) and "base" in data


def parse_pinned_base_from_content(
    content: str, *, allow_missing: bool = False
) -> PinnedBase | None:
    """Read one explicit top-level ``base`` scalar from harness YAML content.

    Returns ``None`` when the content has no top-level ``base`` entry at all
    and ``allow_missing`` is True (approved standalone harnesses have nothing
    pinned to verify). When ``allow_missing`` is False, a missing ``base`` entry
    raises ``HarnessIntegrityError``. A malformed or duplicated ``base`` entry
    still raises: once a file declares ``base``, it must be a single, safely
    pinned URL.
    """
    entries: list[tuple[int, str]] = []
    for line_number, line in enumerate(content.splitlines(), start=1):
        key_match = _BASE_KEY_CANDIDATE.match(line)
        if key_match is None:
            continue
        if key_match.group("key") != "base":
            raise HarnessIntegrityError(
                f"line {line_number}: top-level base key must be unquoted"
            )
        match = _BASE_ENTRY.fullmatch(line)
        if match is None:
            raise HarnessIntegrityError(
                f"line {line_number}: malformed top-level base entry"
            )
        entries.append((line_number, match.group("value")))

    if not entries:
        parsed_base = _parsed_yaml_has_base(content)
        if parsed_base:
            raise HarnessIntegrityError(
                "top-level base entry must use the supported "
                "'base: \"<pinned-url>\"' form"
            )
        if allow_missing:
            if parsed_base is None:
                raise HarnessIntegrityError(
                    "PyYAML is required to confirm a standalone harness omits base"
                )
            return None
        raise HarnessIntegrityError("missing top-level base entry")
    if len(entries) > 1:
        line_numbers = ", ".join(str(line) for line, _ in entries)
        raise HarnessIntegrityError(
            f"duplicate top-level base entries on lines {line_numbers}"
        )

    line_number, raw_value = entries[0]
    try:
        value = _decode_base_scalar(raw_value)
        return parse_pinned_base(value)
    except HarnessIntegrityError as error:
        raise HarnessIntegrityError(f"line {line_number}: {error}") from error


def _is_approved_standalone_basename(
    path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> bool:
    """Return True if the harness path's filename is an approved standalone candidate.

    This only tests the filename (e.g. ``protobot-coordinator.yaml``) against
    ``_STANDALONE_HARNESS_BASENAMES``; it does not inspect whether the file
    actually omits a top-level ``base:`` entry. Use ``_is_standalone_harness``
    to determine true standalone status.
    """
    try:
        resolved_path = Path(path).resolve()
        resolved_root = Path(harness_root).resolve()
        relative = resolved_path.relative_to(resolved_root)
    except (ValueError, OSError):
        return False
    if len(relative.parts) != 1:
        return False
    return relative.parts[0].lower() in _STANDALONE_HARNESS_BASENAMES


def _is_standalone_harness(
    path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> bool:
    """Return True if the harness path is a true standalone harness.

    A file is standalone only when its filename is an approved standalone
    candidate (``_is_approved_standalone_basename``) and it declares no
    top-level ``base:`` entry (``_has_top_level_base``). A name-gated harness
    that carries a top-level ``base:`` pin is base-backed, not standalone.
    """
    return _is_approved_standalone_basename(
        path, harness_root=harness_root
    ) and not _has_top_level_base(path)


def load_pinned_base(
    path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> PinnedBase | None:
    """Read one explicit top-level ``base`` scalar from a harness YAML file.

    Returns ``None`` when an approved standalone harness (e.g.
    ``protobot-coordinator.yaml``) has no top-level ``base`` entry. All other
    harness files require an explicit top-level ``base`` entry.
    """
    # shortcut: only simple one-line top-level scalars are parsed, upgrade if
    # the harness format permits flow-style or complex base nodes.
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise HarnessIntegrityError(
            f"cannot read harness YAML ({type(error).__name__})"
        ) from None
    allow_missing = _is_standalone_harness(path, harness_root=harness_root)
    return parse_pinned_base_from_content(content, allow_missing=allow_missing)


def _display_path(path: Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def inherited_script_fields(path: Path) -> list[str]:
    """Return base script fields this harness overlay does not set itself.

    A harness overlay that declares its own ``pre_script``/``post_script``
    replaces the base value instead of chaining to it (see
    ``.fullsend/README.md``), so only fields absent, null, or exactly empty
    here fall through to the pinned base and need a lock entry. Fullsend
    treats a whitespace-only string as an override, so this check does too.
    """
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return list(INHERITABLE_SCRIPT_FIELDS)

    if yaml is not None:
        try:
            data = yaml.safe_load(content)
        except yaml.YAMLError:
            # A tagged scalar can be valid to Fullsend's decoder but invalid to
            # PyYAML. Fail closed instead of treating the field as overridden.
            return list(INHERITABLE_SCRIPT_FIELDS)
        if not isinstance(data, dict):
            return []

        inherited: list[str] = []
        for field in INHERITABLE_SCRIPT_FIELDS:
            if field not in data:
                inherited.append(field)
                continue
            value = data[field]
            if value is None or (isinstance(value, (str, bytes)) and len(value) == 0):
                inherited.append(field)
        return inherited

    # Without PyYAML, key presence cannot distinguish a local override from a
    # null or empty value that inherits the base script. Require lock coverage
    # for both fields rather than silently skipping enforcement.
    return list(INHERITABLE_SCRIPT_FIELDS)


def _is_lock_version(value: object) -> bool:
    """Accept only the integer lock format version, excluding booleans."""
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value == LOCK_FILE_VERSION
    )


def load_lock_file(repo_root: Path = REPO_ROOT) -> dict | None:
    """Load .fullsend/lock.yaml. Returns None when the file does not exist."""
    path = repo_root / LOCK_FILE_PATH
    try:
        content = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as error:
        raise LockFileError(
            f"cannot read {LOCK_FILE_PATH.as_posix()} ({type(error).__name__})"
        ) from None

    if yaml is None:
        raise LockFileError(f"PyYAML is required to parse {LOCK_FILE_PATH.as_posix()}")

    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError as error:
        raise LockFileError(
            f"{LOCK_FILE_PATH.as_posix()} is not valid YAML: {error}"
        ) from None

    if not isinstance(data, dict):
        raise LockFileError(f"{LOCK_FILE_PATH.as_posix()} must contain a YAML mapping")
    if not _is_lock_version(data.get("version")):
        raise LockFileError(
            f"{LOCK_FILE_PATH.as_posix()} must declare version {LOCK_FILE_VERSION}"
        )
    return data


def _locked_dep_path(url: object) -> str | None:
    """Return the repository path inside a safe locked dependency URL."""
    if not isinstance(url, str):
        return None
    match = _PINNED_DEP_URL.fullmatch(url)
    if match is None:
        return None
    path = match.group("path")
    segments = path.split("/")
    if any(
        segment in {"", ".", ".."} or _SAFE_PATH_SEGMENT.fullmatch(segment) is None
        for segment in segments
    ):
        return None
    return path


def _is_script_dependency_field(field: object) -> bool:
    """Return True for lock fields that fullsend treats as script pins."""
    return (
        isinstance(field, str) and _SCRIPT_DEPENDENCY_FIELD.fullmatch(field) is not None
    )


def _index_locked_dependencies(
    dependencies: object,
) -> tuple[dict[str, dict], list[str]]:
    """Index script dependencies by field and report duplicate definitions."""
    dep_list = dependencies if isinstance(dependencies, list) else []
    locked_by_field: dict[str, dict] = {}
    duplicate_fields: list[str] = []
    for dep in dep_list:
        if not isinstance(dep, dict) or not isinstance(dep.get("field"), str):
            continue
        field = dep["field"]
        if field in locked_by_field:
            duplicate_fields.append(field)
        locked_by_field[field] = dep
    return locked_by_field, duplicate_fields


def _base_scaffold_script_path(declared_path: str, base_path: str = "") -> str | None:
    """Return the base-declared script path relative to its scaffold root.

    Fullsend resolves a base's relative script paths against the parent of the
    base's ``harness/`` directory. A declared path that is not a safe relative
    path returns None; an already-URL script is not lockable and also returns
    None.
    """
    if declared_path.startswith(("http://", "https://")):
        return None
    segments = declared_path.split("/")
    if any(
        segment in {"", ".", ".."} or _SAFE_PATH_SEGMENT.fullmatch(segment) is None
        for segment in segments
    ):
        return None
    scaffold_prefix = posixpath.dirname(posixpath.dirname(base_path))
    if scaffold_prefix in {"", "."}:
        return declared_path
    return f"{scaffold_prefix}/{declared_path}"


def _nonempty_script_value(mapping: object, key: str) -> str | None:
    """Return a non-empty string script value from a mapping."""
    if not isinstance(mapping, dict):
        return None
    value = mapping.get(key)
    if isinstance(value, str) and value != "":
        return value
    return None


def collect_base_script_fields(base_data: object) -> dict[str, str]:
    """Return every script field a pinned base declares for lock coverage."""
    if not isinstance(base_data, dict):
        return {}

    fields: dict[str, str] = {}
    for field in INHERITABLE_SCRIPT_FIELDS:
        value = _nonempty_script_value(base_data, field)
        if value is not None:
            fields[field] = value

    validation_loop = base_data.get("validation_loop")
    value = _nonempty_script_value(validation_loop, "script")
    if value is not None:
        fields["validation_loop.script"] = value

    overlays = base_data.get("overlays")
    if isinstance(overlays, list):
        for index, overlay in enumerate(overlays):
            if not isinstance(overlay, dict):
                continue
            for field in INHERITABLE_SCRIPT_FIELDS:
                value = _nonempty_script_value(overlay, field)
                if value is not None:
                    fields[f"overlays[{index}].{field}"] = value
            overlay_loop = overlay.get("validation_loop")
            value = _nonempty_script_value(overlay_loop, "script")
            if value is not None:
                fields[f"overlays[{index}].validation_loop.script"] = value

    forge = base_data.get("forge")
    if isinstance(forge, dict):
        for platform, forge_config in forge.items():
            if not isinstance(platform, str):
                continue
            for field in INHERITABLE_SCRIPT_FIELDS:
                value = _nonempty_script_value(forge_config, field)
                if value is not None:
                    fields[f"forge.{platform}.{field}"] = value
            forge_loop = (
                forge_config.get("validation_loop")
                if isinstance(forge_config, dict)
                else None
            )
            value = _nonempty_script_value(forge_loop, "script")
            if value is not None:
                fields[f"forge.{platform}.validation_loop.script"] = value

    return fields


def _compute_tree_hash(files: dict[str, str]) -> str:
    """Reproduce Fullsend's deterministic directory-tree SHA-256."""
    entries = sorted(f"{path}:{digest}" for path, digest in files.items())
    return hashlib.sha256(("\n".join(entries) + "\n").encode("utf-8")).hexdigest()


def _dependency_script_sha256(
    dependency: dict, dependency_path: str
) -> tuple[str | None, list[str]]:
    """Return the pinned script hash from a file or directory lock entry.

    Fullsend supports both a single-file pin (``type: script`` or another
    non-directory value) and a directory pin whose ``files`` manifest records
    each script's hash. A directory pin's top-level ``sha256`` covers the whole
    tree, so the script's own hash must come from that manifest. Fullsend pins
    the script's containing directory, so the inherited script's manifest key
    is its basename.
    """
    dependency_sha256 = dependency.get("sha256")
    if (
        not isinstance(dependency_sha256, str)
        or _LOCK_SHA256.fullmatch(dependency_sha256) is None
    ):
        return None, ["has an invalid sha256"]

    if dependency.get("type") != "directory":
        return dependency_sha256, []

    manifest, diagnostics = _directory_manifest(dependency)
    if diagnostics:
        return None, diagnostics

    actual_tree_sha256 = _compute_tree_hash(manifest)
    if dependency_sha256 != actual_tree_sha256:
        diagnostics.append(
            "directory tree SHA-256 mismatch "
            f"(expected {dependency_sha256}, got {actual_tree_sha256})"
        )

    script_name = dependency_path.rsplit("/", maxsplit=1)[-1]
    script_sha256 = manifest.get(script_name)
    if script_sha256 is None:
        diagnostics.append(
            f"directory pin does not contain inherited script {script_name!r}"
        )
    return script_sha256, diagnostics


def _directory_manifest(dependency: dict) -> tuple[dict[str, str], list[str]]:
    """Validate and return a directory pin's file-to-SHA-256 manifest."""
    files = dependency.get("files")
    if not isinstance(files, list) or not files:
        return {}, ["directory pin must include a non-empty files manifest"]

    manifest: dict[str, str] = {}
    diagnostics: list[str] = []
    for index, file_entry in enumerate(files):
        if not isinstance(file_entry, dict):
            diagnostics.append(f"directory pin files[{index}] must be a mapping")
            continue
        file_path = file_entry.get("path")
        file_sha256 = file_entry.get("sha256")
        path_is_safe = _is_safe_manifest_path(file_path)
        digest_is_valid = (
            isinstance(file_sha256, str)
            and _LOCK_SHA256.fullmatch(file_sha256) is not None
        )
        if not path_is_safe:
            diagnostics.append(f"directory pin files[{index}] has an unsafe path")
        if not digest_is_valid:
            diagnostics.append(f"directory pin files[{index}] has an invalid sha256")
        if not path_is_safe or not digest_is_valid:
            continue
        assert isinstance(file_path, str)
        assert isinstance(file_sha256, str)
        if file_path in manifest:
            diagnostics.append(
                f"directory pin files[{index}] duplicates path {file_path!r}"
            )
            continue
        manifest[file_path] = file_sha256

    return manifest, diagnostics


def _is_safe_manifest_path(value: object) -> bool:
    """Return True for a safe relative path within a directory pin."""
    if not isinstance(value, str) or not value or value.startswith("/"):
        return False
    return all(
        segment not in {"", ".", ".."}
        and _SAFE_PATH_SEGMENT.fullmatch(segment) is not None
        for segment in value.split("/")
    )


def _check_harness_lock_coverage(
    path: Path,
    lock_data: dict | None,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
    lock_error: str | None = None,
) -> HarnessLockCoverage:
    """Require a fresh lock entry pinning each inherited base script.

    fullsend's own ``checkLockedHash`` (internal/harness/compose.go) already
    enforces a locked pre_script/post_script hash at run time once
    .fullsend/lock.yaml pins it; this is the repo-hygiene check ensuring
    that pin exists and stays current with the harness overlay.
    """
    try:
        pinned_base = load_pinned_base(path, harness_root=harness_root)
    except HarnessIntegrityError:
        return HarnessLockCoverage([])
    if pinned_base is None and _is_standalone_harness(path, harness_root=harness_root):
        return HarnessLockCoverage([])

    display_path = _display_path(path)
    inherited = tuple(inherited_script_fields(path))

    harness_name = path.stem
    lock_display = LOCK_FILE_PATH.as_posix()
    fields = ", ".join(inherited)
    inheritance = f"inherits base {fields}" if inherited else "composes a pinned base"

    if lock_data is None:
        if lock_error is not None:
            diagnostic = (
                f"{display_path}: {inheritance} but {lock_display} cannot "
                f"be used; fix the lock error reported above and run "
                f"'fullsend lock {harness_name}' to re-pin it"
            )
        else:
            diagnostic = (
                f"{display_path}: {inheritance} with no {lock_display}; "
                f"run 'fullsend lock {harness_name}' to pin it"
            )
        return HarnessLockCoverage(
            [diagnostic],
            pinned_base=pinned_base,
            inherited=inherited,
        )

    harnesses = lock_data.get("harnesses")
    entry = harnesses.get(harness_name) if isinstance(harnesses, dict) else None
    if not isinstance(entry, dict):
        diagnostic = (
            f"{display_path}: {lock_display} has no entry for harness "
            f"{harness_name!r}; run 'fullsend lock {harness_name}' to add one"
        )
        return HarnessLockCoverage(
            [diagnostic],
            pinned_base=pinned_base,
            inherited=inherited,
        )

    try:
        current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:
        return HarnessLockCoverage(
            [f"{display_path}: cannot read harness file ({type(error).__name__})"],
            pinned_base=pinned_base,
            inherited=inherited,
        )

    if entry.get("sha256") != current_hash:
        diagnostic = (
            f"{display_path}: {lock_display} entry for {harness_name!r} is stale; "
            f"run 'fullsend lock --update {harness_name}' to refresh it"
        )
        return HarnessLockCoverage(
            [diagnostic],
            pinned_base=pinned_base,
            inherited=inherited,
        )

    dependencies = entry.get("dependencies")
    dep_list = dependencies if isinstance(dependencies, list) else []
    locked_by_field, duplicate_fields = _index_locked_dependencies(dep_list)
    diagnostics: list[str] = [
        f"{display_path}: {lock_display} entry for {harness_name!r} field "
        f"{field!r} is pinned more than once"
        for field in duplicate_fields
    ]
    if not inherited:
        return HarnessLockCoverage(
            diagnostics,
            pinned_base=pinned_base,
            locked_by_field=locked_by_field,
        )
    script_fields = list(inherited)
    for dep in dep_list:
        if not isinstance(dep, dict):
            continue
        field = dep.get("field")
        if _is_script_dependency_field(field) and field not in script_fields:
            script_fields.append(field)

    base_dir = None
    if pinned_base is not None and pinned_base.base_path:
        base_dir = pinned_base.fetch_url[: -len(pinned_base.base_path)]

    for field in script_fields:
        dep = locked_by_field.get(field)
        if dep is None:
            if field in inherited:
                diagnostics.append(
                    f"{display_path}: {lock_display} entry for {harness_name!r} does "
                    f"not pin inherited {field}; run "
                    f"'fullsend lock --update {harness_name}' to pin it"
                )
            continue

        dep_url = dep.get("url")
        dep_path = _locked_dep_path(dep_url)
        if dep_path is None:
            diagnostics.append(
                f"{display_path}: {lock_display} entry for {harness_name!r} field "
                f"{field!r} has no pinned HTTPS URL"
            )
            continue
        if base_dir is not None and not str(dep_url).startswith(base_dir):
            diagnostics.append(
                f"{display_path}: {lock_display} field {field!r} is pinned to a "
                f"URL outside the base version {display_path} pins; run "
                f"'fullsend lock --update {harness_name}' to re-pin it"
            )
            continue
        _, dependency_diagnostics = _dependency_script_sha256(dep, dep_path)
        for dependency_diagnostic in dependency_diagnostics:
            diagnostics.append(
                f"{display_path}: {lock_display} entry for {harness_name!r} field "
                f"{field!r} {dependency_diagnostic}"
            )

    return HarnessLockCoverage(
        diagnostics,
        pinned_base=pinned_base,
        inherited=inherited,
        locked_by_field=locked_by_field,
    )


def check_harness_lock_coverage(
    path: Path,
    lock_data: dict | None,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
    lock_error: str | None = None,
) -> list[str]:
    """Return diagnostics from the one-shot harness lock coverage check."""
    return _check_harness_lock_coverage(
        path, lock_data, harness_root=harness_root, lock_error=lock_error
    ).diagnostics


@dataclass(frozen=True)
class ReviewProtectedPathsEntry:
    """One resolved ``REVIEW_PROTECTED_PATHS`` assignment in a harness file."""

    line_number: int
    paths: frozenset[str]
    context: str | None = None


def _decode_review_protected_paths_scalar(raw_value: str) -> str:
    """Decode a double-quoted ``REVIEW_PROTECTED_PATHS`` scalar.

    Unlike ``_decode_base_scalar``, a trailing ``#`` line comment (e.g.
    ``# yamllint disable-line rule:line-length``) is allowed after the
    closing quote.
    """
    value = raw_value.strip()
    if not value:
        raise HarnessIntegrityError(f"{_REVIEW_PROTECTED_PATHS_KEY} has no value")
    if not value.startswith('"'):
        raise HarnessIntegrityError(
            f"{_REVIEW_PROTECTED_PATHS_KEY} value must be double-quoted"
        )
    try:
        decoded, end = json.JSONDecoder().raw_decode(value)
    except json.JSONDecodeError as error:
        raise HarnessIntegrityError(
            f"malformed double-quoted {_REVIEW_PROTECTED_PATHS_KEY} value"
        ) from error
    if not isinstance(decoded, str):
        raise HarnessIntegrityError(
            f"{_REVIEW_PROTECTED_PATHS_KEY} value must be a string"
        )
    if "\\" in value[:end]:
        raise HarnessIntegrityError(
            f"{_REVIEW_PROTECTED_PATHS_KEY} value must use literal characters"
        )
    suffix = value[end:].strip()
    if suffix and not suffix.startswith("#"):
        raise HarnessIntegrityError(
            f"{_REVIEW_PROTECTED_PATHS_KEY} value must be one YAML scalar"
        )
    return decoded


def _has_flow_syntax(line: str) -> bool:
    """Return True if line contains '{' or '}' outside quoted strings and comments."""
    in_double = False
    in_single = False
    escape = False
    for char in line:
        if escape:
            escape = False
            continue
        if char == "\\" and in_double:
            escape = True
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            continue
        if not in_double and not in_single:
            if char == "#":
                break
            if char in "{}":
                return True
    return False


def _is_review_harness_basename(name: str) -> bool:
    """Return True if the filename indicates a review harness."""
    lower_name = Path(name).name.lower().lstrip(".")
    stem = Path(lower_name).stem
    suffix = Path(name).suffix.lower()
    return suffix in {".yaml", ".yml"} and (
        lower_name in _REVIEW_HARNESS_BASENAMES
        or stem == "review"
        or stem.startswith(("review-", "review_"))
    )


def _is_review_harness(
    path: Path,
    content: str | None = None,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> bool:
    """Return True if the file or its pinned base URL indicates a review harness."""
    if _is_review_harness_basename(path.name):
        return True
    try:
        if content is None:
            content = path.read_text(encoding="utf-8-sig")
        pinned_base = parse_pinned_base_from_content(
            content,
            allow_missing=_is_standalone_harness(path, harness_root=harness_root),
        )
    except (HarnessIntegrityError, OSError, UnicodeError) as error:
        raise HarnessIntegrityError(
            f"cannot determine harness role: {error}"
        ) from error
    if pinned_base is None:
        return False
    base_filename = Path(pinned_base.base_path).name
    return _is_review_harness_basename(base_filename)


def _parse_harness_yaml_env(
    content: str,
) -> tuple[frozenset[str], list[ReviewProtectedPathsEntry]]:
    """Parse declared env contexts and REVIEW_PROTECTED_PATHS entries, failing closed."""
    anchors: dict[str, frozenset[str]] = {}
    entries: list[ReviewProtectedPathsEntry] = []
    declared_contexts: set[str] = set()
    top_level: str | None = None
    context_indent: int | None = None
    current_context: str | None = None

    for line_number, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped == "---":
            continue
        indent_len = len(line) - len(line.lstrip())
        if "\t" in line[:indent_len]:
            raise HarnessIntegrityError(
                f"line {line_number}: tabs are not permitted in YAML indentation"
            )

        match = _REVIEW_PROTECTED_PATHS_LINE.match(line)
        if indent_len == 0:
            if match is not None:
                top_level = None
                context_indent = None
                current_context = None
            else:
                if re.match(r"^env:[ \t]*[^#\s]", line) or (
                    line.startswith("env:") and _has_flow_syntax(line)
                ):
                    raise HarnessIntegrityError(
                        f"line {line_number}: flow-style or inline values under "
                        f"'env' are not supported"
                    )
                top_match = _TOP_LEVEL_KEY.match(line)
                new_top_level = (
                    top_match.group("key") if top_match is not None else None
                )
                if new_top_level == "env" and top_level == "env":
                    raise HarnessIntegrityError(
                        f"line {line_number}: duplicate 'env' block"
                    )
                top_level = new_top_level
                context_indent = None
                current_context = None
                continue
        elif top_level == "env":
            if _has_flow_syntax(line):
                raise HarnessIntegrityError(
                    f"line {line_number}: flow-style syntax is not supported under 'env'"
                )
            if context_indent is None:
                mapping_match = _MAPPING_KEY.match(line)
                if mapping_match is None:
                    raise HarnessIntegrityError(
                        f"line {line_number}: unrecognized or unsupported line under 'env'"
                    )
                context_indent = indent_len
                current_context = mapping_match.group("key")
                declared_contexts.add(current_context)
                continue
            if indent_len == context_indent:
                mapping_match = _MAPPING_KEY.match(line)
                if mapping_match is None:
                    raise HarnessIntegrityError(
                        f"line {line_number}: unrecognized or unsupported line under 'env'"
                    )
                current_context = mapping_match.group("key")
                declared_contexts.add(current_context)
                continue
            if indent_len < context_indent:
                raise HarnessIntegrityError(
                    f"line {line_number}: inconsistent indentation under 'env'"
                )
            if match is None and _ENV_VAR_LINE.match(line) is None:
                raise HarnessIntegrityError(
                    f"line {line_number}: unrecognized line under 'env.{current_context}'"
                )

        if match is None:
            continue
        rest = match.group("rest").strip()

        anchor_match = _YAML_ANCHOR_VALUE.match(rest)
        alias_match = _YAML_ALIAS_VALUE.match(rest)
        try:
            if anchor_match is not None:
                decoded = _decode_review_protected_paths_scalar(
                    anchor_match.group("value")
                )
                paths = frozenset(
                    item.strip() for item in decoded.split(",") if item.strip()
                )
                anchors[anchor_match.group("anchor")] = paths
            elif alias_match is not None:
                anchor_name = alias_match.group("alias")
                if anchor_name not in anchors:
                    raise HarnessIntegrityError(
                        f"{_REVIEW_PROTECTED_PATHS_KEY} references undefined "
                        f"anchor '{anchor_name}'"
                    )
                paths = anchors[anchor_name]
            else:
                decoded = _decode_review_protected_paths_scalar(rest)
                paths = frozenset(
                    item.strip() for item in decoded.split(",") if item.strip()
                )
        except HarnessIntegrityError as error:
            raise HarnessIntegrityError(f"line {line_number}: {error}") from error

        entries.append(ReviewProtectedPathsEntry(line_number, paths, current_context))
    return frozenset(declared_contexts), entries


def parse_declared_env_contexts(content: str) -> frozenset[str]:
    """Return the execution context names declared under ``env:``."""
    contexts, _ = _parse_harness_yaml_env(content)
    return contexts


def parse_review_protected_paths_entries(
    content: str,
) -> list[ReviewProtectedPathsEntry]:
    """Return each resolved ``REVIEW_PROTECTED_PATHS`` entry in a harness file.

    Supports the file's plain double-quoted scalar, YAML-anchor (``&name``),
    and YAML-alias (``*name``) forms so ``env.sandbox`` and ``env.runner``
    can share one definition without duplicating the path list. Also supports
    top-level (non-``env``-nested) declarations.

    Entries must exactly match the taxonomy strings and
    ``ADDITIONAL_REQUIRED_PROTECTED_PATHS`` (directory prefixes require the
    trailing slash, and must not include leading ``./``).
    """
    _, entries = _parse_harness_yaml_env(content)
    return entries


def _strip_go_comments(source: str) -> str:
    """Strip Go line (//) and block (/* */) comments outside string literals."""
    pattern = re.compile(
        r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\\\"])*\"|`[^`]*`",
        re.DOTALL,
    )

    def replacer(match: re.Match[str]) -> str:
        matched = match.group(0)
        if matched.startswith("/"):
            return " "
        return matched

    return pattern.sub(replacer, source)


def _extract_go_string_literals(source: str, var_name: str) -> list[str]:
    """Return the quoted string literals in one taxonomy.go map or slice.

    Expects an individual top-level declaration in the form:
        var <var_name> = (map[string]bool|[]string){ ... }
    This shape is a documented hard requirement of taxonomy.go so the Python
    gate checker can extract taxonomy paths without requiring the Go toolchain.
    """
    cleaned = _strip_go_comments(source)
    var_pattern = re.compile(rf"\bvar\s+{re.escape(var_name)}\b")
    if var_pattern.search(cleaned) is None:
        raise HarnessIntegrityError(
            f"cannot find 'var {var_name}' in {TAXONOMY_RELATIVE_PATH} "
            f"(expected top-level 'var {var_name} = ...{{' declaration)"
        )
    open_brace_pattern = re.compile(
        rf"\bvar\s+{re.escape(var_name)}\b(?:(?!\b(?:var|func|const|type)\b).)*?\{{",
        re.DOTALL,
    )
    match = open_brace_pattern.search(cleaned)
    if match is None:
        raise HarnessIntegrityError(
            f"cannot find opening brace for 'var {var_name}' in {TAXONOMY_RELATIVE_PATH} "
            f"(expected top-level 'var {var_name} = ...{{' declaration)"
        )

    open_brace_idx = match.end() - 1
    depth = 1
    max_depth = 1
    body_start = open_brace_idx + 1
    body_end = -1
    in_string = False
    escape = False
    in_raw_string = False

    i = body_start
    while i < len(cleaned):
        char = cleaned[i]
        if in_raw_string:
            if char == "`":
                in_raw_string = False
        elif in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
        else:
            if char == '"':
                in_string = True
            elif char == "`":
                in_raw_string = True
            elif char == "{":
                depth += 1
                max_depth = max(max_depth, depth)
            elif char == "}":
                depth -= 1
                if depth == 0:
                    body_end = i
                    break
        i += 1

    if body_end == -1 or depth != 0:
        raise HarnessIntegrityError(
            f"unbalanced braces for {var_name!r} in {TAXONOMY_RELATIVE_PATH}"
        )
    if max_depth > 1:
        raise HarnessIntegrityError(
            f"unexpected nested brace in {var_name!r} in {TAXONOMY_RELATIVE_PATH}"
        )
    body = cleaned[body_start:body_end]
    return re.findall(r'"((?:[^"\\]|\\.)*)"', body)


def load_taxonomy_protected_paths() -> frozenset[str]:
    """Return every Specification- and Process-class path from taxonomy.go.

    ``validator/internal/taxonomy/taxonomy.go`` is the single source of truth
    for these classes (ADR-0004); this reads it directly so the Python check
    cannot drift from the Go taxonomy it mirrors.
    """
    path = REPO_ROOT / TAXONOMY_RELATIVE_PATH
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise HarnessIntegrityError(
            f"cannot read {TAXONOMY_RELATIVE_PATH} ({type(error).__name__})"
        ) from None
    paths: set[str] = set()
    for var_name in _TAXONOMY_SET_NAMES:
        paths.update(_extract_go_string_literals(source, var_name))

    cleaned = _strip_go_comments(source)
    declared_vars = set(
        re.findall(
            r"\bvar\s+(\w+)\s*=\s*(?:map\[string\]bool|\[\]string)",
            cleaned,
        )
    )
    expected_vars = set(_TAXONOMY_SET_NAMES)
    unexpected = sorted(declared_vars - expected_vars)
    missing = sorted(expected_vars - declared_vars)
    if unexpected or missing:
        details = []
        if unexpected:
            details.append(
                f"unexpected classification variable(s): {', '.join(unexpected)}"
            )
        if missing:
            details.append(f"missing classification variable(s): {', '.join(missing)}")
        raise HarnessIntegrityError(
            f"{TAXONOMY_RELATIVE_PATH}: taxonomy structure mismatch: {'; '.join(details)}"
        )
    return frozenset(paths)


def required_protected_paths() -> frozenset[str]:
    """Return every path ``REVIEW_PROTECTED_PATHS`` must cover."""
    taxonomy_paths = load_taxonomy_protected_paths()
    overlap = sorted(taxonomy_paths & ADDITIONAL_REQUIRED_PROTECTED_PATHS)
    if overlap:
        raise HarnessIntegrityError(
            f"ADDITIONAL_REQUIRED_PROTECTED_PATHS duplicates taxonomy.go "
            f"path(s): {', '.join(overlap)}"
        )
    return taxonomy_paths | ADDITIONAL_REQUIRED_PROTECTED_PATHS


def _attribute_taxonomy_diagnostic(error: HarnessIntegrityError) -> str:
    """Format a HarnessIntegrityError originating from taxonomy parsing.

    Ensures the diagnostic string is attributed to TAXONOMY_RELATIVE_PATH if not
    already prefixed with the taxonomy file path or read error prefix.
    """
    message = str(error)
    if message.startswith(
        (str(TAXONOMY_RELATIVE_PATH), f"cannot read {TAXONOMY_RELATIVE_PATH}")
    ):
        return message
    return f"{TAXONOMY_RELATIVE_PATH}: {message}"


def check_taxonomy_integrity() -> list[str]:
    """Validate that taxonomy.go can be loaded and stays disjoint from additional paths.

    Emits a top-level diagnostic naming ``taxonomy.go`` as the source if
    ``ADDITIONAL_REQUIRED_PROTECTED_PATHS`` duplicates any taxonomy path.
    """
    try:
        load_taxonomy_protected_paths()
        required_protected_paths()
    except HarnessIntegrityError as error:
        return [_attribute_taxonomy_diagnostic(error)]
    return []


def check_review_protected_paths(
    path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> list[str]:
    """Return diagnostics for ``REVIEW_PROTECTED_PATHS`` taxonomy coverage.

    For review harness files (identified by basename or pinned base URL),
    ``REVIEW_PROTECTED_PATHS`` is mandatory and its absence is reported as a
    diagnostic. For other harness files, returns no diagnostics, without
    reading the taxonomy, when the file does not set ``REVIEW_PROTECTED_PATHS``
    at all.

    Paths are matched by exact string equality; directory prefixes must include
    trailing slashes and omit leading ``./``.
    """
    display_path = _display_path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        return [f"{display_path}: cannot read harness YAML ({type(error).__name__})"]

    try:
        declared_contexts, entries = _parse_harness_yaml_env(content)
    except HarnessIntegrityError as error:
        return [f"{display_path}: {error}"]
    if not entries:
        try:
            if _is_review_harness(path, content, harness_root=harness_root):
                return [
                    f"{display_path}: missing required {_REVIEW_PROTECTED_PATHS_KEY}"
                ]
        except HarnessIntegrityError as error:
            return [f"{display_path}: {error}"]
        return []

    diagnostics: list[str] = []
    present_contexts = {entry.context for entry in entries if entry.context is not None}
    missing_contexts = sorted(declared_contexts - present_contexts)
    for missing_context in missing_contexts:
        diagnostics.append(
            f"{display_path}: missing required {_REVIEW_PROTECTED_PATHS_KEY} "
            f"in env.{missing_context}"
        )

    try:
        required = required_protected_paths()
    except HarnessIntegrityError as error:
        diagnostics.append(_attribute_taxonomy_diagnostic(error))
        return diagnostics

    for entry in entries:
        if not entry.paths:
            diagnostics.append(
                f"{display_path}: line {entry.line_number}: "
                f"{_REVIEW_PROTECTED_PATHS_KEY} must not be empty"
            )
            continue
        missing = sorted(required - entry.paths)
        if missing:
            diagnostics.append(
                f"{display_path}: line {entry.line_number}: "
                f"{_REVIEW_PROTECTED_PATHS_KEY} is missing required taxonomy "
                f"path(s): {', '.join(missing)}"
            )
        disallowed = sorted(DISALLOWED_PROTECTED_PATHS & entry.paths)
        if disallowed:
            diagnostics.append(
                f"{display_path}: line {entry.line_number}: "
                f"{_REVIEW_PROTECTED_PATHS_KEY} must not include Implementation-"
                f"class path(s): {', '.join(disallowed)}"
            )
    return diagnostics


def _set_response_socket_timeout(response: object, timeout: float) -> None:
    """Keep each body read within the smaller per-operation/total timeout."""
    response_stream = getattr(response, "fp", None)
    raw_stream = getattr(response_stream, "raw", None)
    response_socket = getattr(raw_stream, "_sock", None)
    if response_socket is not None:
        response_socket.settimeout(timeout)


def _read_response_content(response: object) -> bytes:
    """Read a bounded response incrementally under a total time deadline."""
    deadline = monotonic() + NETWORK_READ_DEADLINE_SECONDS
    response_reader = getattr(response, "read1", None)
    if response_reader is None:
        response_reader = response.read

    chunks: list[bytes] = []
    size = 0
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise _ResponseReadDeadlineError(
                f"response read exceeded the {NETWORK_READ_DEADLINE_SECONDS}-second deadline"
            )
        _set_response_socket_timeout(
            response,
            min(NETWORK_TIMEOUT_SECONDS, remaining),
        )
        chunk = response_reader(
            min(RESPONSE_READ_CHUNK_BYTES, MAX_RESPONSE_BYTES + 1 - size)
        )
        if monotonic() > deadline:
            raise _ResponseReadDeadlineError(
                f"response read exceeded the {NETWORK_READ_DEADLINE_SECONDS}-second deadline"
            )
        if not chunk:
            break
        size += len(chunk)
        if size > MAX_RESPONSE_BYTES:
            raise _ResponseTooLargeError(
                f"pinned base response exceeds the {MAX_RESPONSE_BYTES}-byte limit"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _response_url(response: object) -> str | None:
    """Return the final URL when the response exposes it."""
    geturl = getattr(response, "geturl", None)
    if callable(geturl):
        url = geturl()
    else:
        url = getattr(response, "url", None)
    return url if isinstance(url, str) else None


class _PrivilegeLevelsParseResult(NamedTuple):
    """Result of parsing top-level privilege_levels."""

    levels: dict[str, str] | None
    diagnostics: list[str]


def _parse_privilege_levels(
    content: str,
) -> _PrivilegeLevelsParseResult:
    """Parse top-level privilege_levels from harness YAML content.

    Returns (levels, diagnostics). If more than one top-level occurrence is
    found, returns (None, ["duplicate top-level privilege_levels entries"]).
    If no top-level occurrence is found, returns (None, []).
    """
    lines = content.splitlines()
    occurrences: list[dict[str, str]] = []
    idx = 0

    while idx < len(lines):
        line = lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped == "---":
            idx += 1
            continue

        m = _PRIVILEGE_LEVELS_LINE.match(line)
        if not m:
            idx += 1
            continue

        rest = m.group("rest").strip()
        if rest.startswith("#"):
            rest = ""

        if rest.startswith("{"):
            flow_content = rest
            while "}" not in flow_content and idx + 1 < len(lines):
                idx += 1
                flow_content += " " + lines[idx].strip()
            flow_content = flow_content.split("#")[0].strip()
            if flow_content.startswith("{") and flow_content.endswith("}"):
                flow_body = flow_content[1:-1].strip()
                if not flow_body:
                    occurrences.append({})
                else:
                    levels: dict[str, str] = {}
                    malformed = False
                    for part in flow_body.split(","):
                        part = part.strip()
                        if not part:
                            continue
                        if ":" not in part:
                            malformed = True
                            break
                        k, v = part.split(":", 1)
                        levels[k.strip().strip("\"'")] = v.strip().strip("\"'")
                    if malformed:
                        occurrences.append({"__malformed__": "true"})
                    else:
                        occurrences.append(levels)
            else:
                occurrences.append({"__malformed__": "true"})
            idx += 1
            continue

        if not rest:
            levels = {}
            block_indent: int | None = None
            malformed = False
            idx += 1
            while idx < len(lines):
                child_raw = lines[idx]
                child_stripped = child_raw.strip()
                if not child_stripped or child_stripped.startswith("#"):
                    idx += 1
                    continue
                if child_stripped == "---":
                    break
                indent_len = len(child_raw) - len(child_raw.lstrip())
                if indent_len == 0:
                    break
                if block_indent is None:
                    block_indent = indent_len
                elif indent_len < block_indent:
                    break

                child_line = child_raw.split("#")[0].strip()
                if not child_line:
                    idx += 1
                    continue
                if ":" not in child_line:
                    malformed = True
                else:
                    k, v = child_line.split(":", 1)
                    levels[k.strip().strip("\"'")] = v.strip().strip("\"'")
                idx += 1

            if malformed:
                occurrences.append({"__malformed__": "true"})
            else:
                occurrences.append(levels)
            continue

        occurrences.append({"__malformed__": "true"})
        idx += 1

    if not occurrences:
        return _PrivilegeLevelsParseResult(None, [])
    if len(occurrences) > 1:
        return _PrivilegeLevelsParseResult(
            None, ["duplicate top-level privilege_levels entries"]
        )
    return _PrivilegeLevelsParseResult(occurrences[0], [])


def check_coordinator_privilege_levels(
    path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> list[str]:
    """Validate privilege_levels for approved coordinator harness files.

    For coordinator harnesses (standalone or base-backed), privilege_levels
    is mandatory and must explicitly set pre_script: read, runtime: read,
    and post_script: write. Base-inherited privilege levels are not resolved
    by this offline check, so a base-backed coordinator must declare local
    privilege_levels as well. Other harnesses return no diagnostics.
    """
    if not _is_approved_standalone_basename(path, harness_root=harness_root):
        return []

    display_path = _display_path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        return [f"{display_path}: cannot read harness YAML ({type(error).__name__})"]

    levels, parse_diagnostics = _parse_privilege_levels(content)
    if parse_diagnostics:
        return [f"{display_path}: {diag}" for diag in parse_diagnostics]

    if levels is None:
        if _has_top_level_base(path):
            return [
                (
                    f"{display_path}: declares base: but no local privilege_levels; "
                    "base-inherited privilege levels are not resolved by this "
                    "offline check, so coordinator privilege levels cannot be "
                    "determined"
                )
            ]
        return [f"{display_path}: missing required privilege_levels"]

    if levels != _REQUIRED_COORDINATOR_PRIVILEGE_LEVELS:
        return [
            (
                f"{display_path}: invalid privilege_levels "
                "(expected pre_script: read, runtime: read, post_script: write)"
            )
        ]
    return []


class _TopLevelScalarFieldsParseResult(NamedTuple):
    """Result of parsing top-level scalar fields from harness YAML content."""

    fields: dict[str, str]
    diagnostics: list[str]


@functools.cache
def _top_level_scalar_key_pattern(field_names: tuple[str, ...]) -> re.Pattern[str]:
    """Compile a column-0 key-line pattern for the given field names.

    Matches a bare key, a ``"double-quoted"`` key, or a ``'single-quoted'``
    key, each optionally followed by whitespace before the colon (e.g.
    ``key : value``), so quoted and spaced top-level keys are recognized
    the same way bare ones are (issue #851, observation N2).
    """
    alternation = "|".join(re.escape(name) for name in field_names)
    return re.compile(
        rf'^(?:"(?P<dkey>{alternation})"|\'(?P<skey>{alternation})\'|'
        rf"(?P<key>{alternation}))[ \t]*:[ \t]*(?P<rest>.*)$"
    )


def _parse_top_level_scalar_value(rest: str) -> str | None:
    """Parse one top-level scalar field's raw value text (after the colon).

    A ``"double"`` or ``'single'`` quoted scalar is matched in full before
    any trailing ``#`` comment is stripped, so a literal ``#`` inside the
    quotes is preserved instead of truncating the value early (issue #851,
    observation N3). A quoted scalar followed by trailing text that is not
    a ``#`` comment is malformed and discarded. An unquoted value is still
    truncated at its first ``#``. Returns None for an empty, comment-only,
    or malformed scalar.
    """
    rest = rest.strip()
    if not rest:
        return None
    if rest.startswith('"'):
        match = _DOUBLE_QUOTED_SCALAR_LINE.match(rest)
        if match is None:
            return None
        trailing = match.group("trailing").strip()
        if trailing and not trailing.startswith("#"):
            return None
        return match.group("val") or None
    if rest.startswith("'"):
        match = _SINGLE_QUOTED_SCALAR_LINE.match(rest)
        if match is None:
            return None
        trailing = match.group("trailing").strip()
        if trailing and not trailing.startswith("#"):
            return None
        return match.group("val").replace("''", "'") or None
    rest = rest.split("#", 1)[0].strip()
    return rest or None


def _parse_top_level_scalar_fields(
    content: str, field_names: tuple[str, ...]
) -> _TopLevelScalarFieldsParseResult:
    """Parse first-seen top-level scalar fields, flagging duplicates.

    Only a column-0 key counts: an indented key under a nested mapping is
    not a top-level declaration. A key may be bare, ``"double-quoted"``, or
    ``'single-quoted'``, with optional whitespace before the colon. Each
    key declared more than once at the top level -- regardless of whether
    either declaration has a value -- is omitted from ``fields`` and
    reported as a ``"duplicate top-level {key} entries"`` diagnostic,
    mirroring ``_parse_privilege_levels`` (issue #851, observation N1):
    silently keeping the first value hid an invalid duplicate declaration
    instead of diagnosing it.
    """
    pattern = _top_level_scalar_key_pattern(field_names)
    fields: dict[str, str] = {}
    seen: set[str] = set()
    duplicate_keys: list[str] = []
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped == "---":
            continue
        match = pattern.match(line)
        if match is None:
            continue
        key = match.group("key") or match.group("dkey") or match.group("skey")
        if key in seen:
            if key not in duplicate_keys:
                duplicate_keys.append(key)
            fields.pop(key, None)
            continue
        seen.add(key)
        value = _parse_top_level_scalar_value(match.group("rest"))
        if value is not None:
            fields[key] = value
    diagnostics = [f"duplicate top-level {key} entries" for key in duplicate_keys]
    return _TopLevelScalarFieldsParseResult(fields, diagnostics)


def _parse_agent_field(content: str) -> str | None:
    """Return a harness file's top-level ``agent:`` scalar value, or None.

    Only a column-0 ``agent:`` key counts: an indented key under a nested
    mapping is not a top-level declaration. Built on
    ``_parse_top_level_scalar_fields`` (issue #851, observation N2), which
    this shares with ``check_harness_local_file_references`` instead of
    duplicating the parsing loop. A duplicate top-level ``agent:``
    declaration is dropped the same way a single empty one is; callers that
    need the duplicate diagnostic call ``_parse_top_level_scalar_fields``
    directly.
    """
    return _parse_top_level_scalar_fields(content, ("agent",)).fields.get("agent")


def parse_agent_frontmatter(content: str) -> tuple[dict | None, list[str]]:
    """Parse an agent definition's leading YAML frontmatter block.

    Returns ``(frontmatter, diagnostics)``. The file must begin with a line
    that is exactly ``---`` and contain a matching closing ``---`` line; the
    text between them is parsed as a YAML mapping. On any failure,
    ``frontmatter`` is ``None`` and ``diagnostics`` explains why.
    """
    split = split_frontmatter(content)
    if split is None:
        # Distinguish the two failure modes split_frontmatter reports only
        # as None: an opening delimiter on the first line means the closing
        # delimiter is missing; anything else means the block never opened.
        lines = content.splitlines(keepends=True)
        first_line = lines[0].rstrip("\n") if lines else ""
        if re.fullmatch(r"---[ \t]*", first_line):
            return None, ["missing closing YAML frontmatter delimiter ('---')"]
        return None, ["missing YAML frontmatter delimiter ('---') at start of file"]

    if yaml is None:
        return None, ["PyYAML is required to validate agent frontmatter"]

    frontmatter_text, _body = split
    try:
        data = yaml.safe_load(frontmatter_text)
    except yaml.YAMLError as error:
        return None, [f"cannot parse YAML frontmatter: {error}"]

    if not isinstance(data, dict):
        return None, ["YAML frontmatter must be a mapping"]
    return data, []


def _normalize_agent_tools(value: object) -> list[str] | None:
    """Normalize a frontmatter ``tools`` value into a tool-name list.

    Accepts a comma-separated string (e.g. ``"Read, Write"``) or a YAML list
    of strings; returns lowercase tool names. Returns ``None`` when the
    value's shape is neither, so a caller can distinguish "wrong shape" from
    "empty".
    """
    if isinstance(value, str):
        return [part.strip().lower() for part in value.split(",") if part.strip()]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [item.strip().lower() for item in value if item.strip()]
    return None


def _harnesses_naming_agent(
    agent_path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> list[Path]:
    """Return harness files whose top-level ``agent:`` field names this agent.

    A harness names an agent when its ``agent:`` scalar, resolved relative to
    ``harness_root.parent``, points at ``agent_path``. An agent file matched
    by zero harnesses is unreferenced. Results are sorted by harness path.
    """
    try:
        resolved_agent = agent_path.resolve()
    except OSError:
        return []

    matches: list[Path] = []
    for harness_path in sorted(
        (*harness_root.rglob("*.yaml"), *harness_root.rglob("*.yml"))
    ):
        try:
            harness_content = harness_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        declared_agent = _parse_agent_field(harness_content)
        if declared_agent is None:
            continue
        try:
            candidate = (harness_root.parent / declared_agent).resolve()
        except OSError:
            continue
        if candidate == resolved_agent:
            matches.append(harness_path)
    return matches


def _agent_runtime_privilege(
    agent_path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
    naming_harnesses: list[Path] | None = None,
) -> tuple[str | None, list[str]]:
    """Return ``(runtime, diagnostics)`` for the harness(es) naming this agent.

    Returns ``(None, [])`` when no harness file's top-level ``agent:`` field
    resolves to this agent file. When a naming harness declares a top-level
    ``agent:`` but no top-level ``privilege_levels`` (for example, a harness
    that leaves privilege levels to a pinned ``base:``), that is reported as
    a diagnostic rather than silently treated as unrestricted: this offline
    gate makes no network call, so it cannot resolve a base-inherited
    ``privilege_levels`` block, and a harness that declares a local ``agent:``
    is required to declare local ``privilege_levels`` alongside it. When a
    naming harness's ``privilege_levels`` block fails to parse, declares
    no truthy ``runtime``, or declares a ``runtime`` that is not ``read`` or
    ``write`` (case-insensitively, after stripping whitespace) -- including
    YAML falsy/boolean/null literals, typos, or other unrecognized strings
    -- that is also reported as a diagnostic instead of silently skipping
    tool restrictions. When the same agent is named by several harnesses,
    the agent's tools are restricted if any naming harness resolves
    ``runtime: read``.
    """
    diagnostics: list[str] = []
    runtimes: list[str] = []

    if naming_harnesses is None:
        naming_harnesses = _harnesses_naming_agent(
            agent_path, harness_root=harness_root
        )

    for harness_path in naming_harnesses:
        try:
            harness_content = harness_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        levels, parse_diagnostics = _parse_privilege_levels(harness_content)
        if parse_diagnostics:
            diagnostics.extend(
                f"{_display_path(harness_path)}: {diag}" for diag in parse_diagnostics
            )
            continue
        if levels is not None and (
            not isinstance(levels, dict) or "__malformed__" in levels
        ):
            diagnostics.append(
                f"{_display_path(harness_path)}: invalid privilege_levels mapping"
            )
            continue
        if levels is None:
            diagnostics.append(
                f"{_display_path(harness_path)}: declares agent: but no local "
                "privilege_levels; base-inherited privilege levels are not "
                "resolved by this offline check, so runtime tool restrictions "
                "cannot be determined"
            )
            continue
        runtime = levels.get("runtime")
        if isinstance(runtime, str):
            runtime = runtime.strip()
        normalized_runtime = "" if runtime is None else str(runtime).strip().lower()
        if not runtime or normalized_runtime in _YAML_FALSY_SCALARS:
            diagnostics.append(
                f"{_display_path(harness_path)}: privilege_levels.runtime cannot be determined"
            )
            continue
        if normalized_runtime not in _VALID_RUNTIME_PRIVILEGE_LEVELS:
            diagnostics.append(
                f"{_display_path(harness_path)}: invalid privilege_levels.runtime "
                f"'{runtime}' (expected 'read' or 'write')"
            )
            continue
        runtimes.append(normalized_runtime)

    matched_runtime = "read" if "read" in runtimes else next(iter(runtimes), None)
    return matched_runtime, diagnostics


def check_agent_frontmatter(
    path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> list[str]:
    """Validate one ``.fullsend/agents/*.md`` file's YAML frontmatter.

    Requires valid frontmatter declaring non-empty ``name``, ``description``,
    and ``tools`` keys, with ``tools`` an explicit non-empty string or list
    (never silently defaulting to the runtime's full tool set). The file must
    also be referenced by at least one harness file's top-level ``agent:``
    field under ``harness_root``; an unreferenced agent file serves no
    operational purpose and is rejected outright. When the harness naming
    this agent declares ``privilege_levels.runtime: read``, ``tools`` must
    omit ``bash`` and ``edit`` and contain only tools on the read-runtime
    allowlist (``read``, ``write``, ``grep``, ``find``, ``ls``).
    """
    display_path = _display_path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        return [f"{display_path}: cannot read agent file ({type(error).__name__})"]

    frontmatter, diagnostics = parse_agent_frontmatter(content)
    if diagnostics:
        return [f"{display_path}: {diag}" for diag in diagnostics]

    missing_keys = [
        key for key in _AGENT_FRONTMATTER_REQUIRED_KEYS if not frontmatter.get(key)
    ]
    if missing_keys:
        return [
            f"{display_path}: frontmatter missing required key(s): "
            + ", ".join(missing_keys)
        ]

    tools = _normalize_agent_tools(frontmatter["tools"])
    if not tools:
        return [
            (
                f"{display_path}: frontmatter 'tools' must be a non-empty string "
                "or list of tool names"
            )
        ]

    result: list[str] = []
    naming_harnesses = _harnesses_naming_agent(path, harness_root=harness_root)
    if not naming_harnesses:
        result.append(
            f"{display_path}: agent definition is not referenced by any "
            f"harness under {_display_path(harness_root)}/"
        )
    runtime, privilege_diagnostics = _agent_runtime_privilege(
        path,
        harness_root=harness_root,
        naming_harnesses=naming_harnesses,
    )
    result.extend(privilege_diagnostics)
    if runtime == "read":
        disallowed = sorted(set(tools) & _AGENT_READ_RUNTIME_DISALLOWED_TOOLS)
        if disallowed:
            result.append(
                f"{display_path}: tools declares mutation tool(s) "
                + ", ".join(disallowed)
                + " not permitted under privilege_levels.runtime: read"
            )
        unknown = sorted(
            set(tools)
            - _AGENT_READ_RUNTIME_ALLOWED_TOOLS
            - _AGENT_READ_RUNTIME_DISALLOWED_TOOLS
        )
        if unknown:
            allowed = ", ".join(sorted(_AGENT_READ_RUNTIME_ALLOWED_TOOLS))
            result.append(
                f"{display_path}: tools declares unrecognized tool(s) "
                + ", ".join(unknown)
                + f" not on the read-runtime allowlist ({allowed})"
            )
    return result


def discover_agent_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Return Markdown agent definition files inside the configured agent directory."""
    directory = repo_root / AGENT_DIRECTORY
    return sorted(directory.glob("*.md"))


def check_agent_files(
    files: Iterable[Path],
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> list[str]:
    """Validate each agent definition file and collect all diagnostics."""
    diagnostics: list[str] = []
    for path in sorted(files):
        diagnostics.extend(check_agent_frontmatter(path, harness_root=harness_root))
    return diagnostics


def _fetch_pinned_content(
    fetch_url: str, display_path: str, *, url_label: str = "pinned base URL"
) -> tuple[bytes | None, list[str]]:
    """Fetch one pinned raw URL; return its bytes, or None with diagnostics.

    ``url_label`` names the URL in fetch diagnostics; it defaults to the
    pinned base wording used by the base-fetch call sites.
    """
    try:
        opener = urllib.request.build_opener(_NoRedirectHandler())
        with opener.open(
            fetch_url,
            timeout=NETWORK_TIMEOUT_SECONDS,
        ) as response:
            response_url = _response_url(response)
            if response_url != fetch_url:
                raise _UnexpectedRedirectError(
                    f"final response URL is missing or differs from {url_label}"
                )
            return _read_response_content(response), []
    except (
        _UnexpectedRedirectError,
        _ResponseTooLargeError,
        _ResponseReadDeadlineError,
    ) as error:
        return None, [f"{display_path}: {error}"]
    except TimeoutError:
        return None, [f"{display_path}: timed out while fetching {url_label}"]
    except (OSError, http.client.HTTPException):
        return None, [f"{display_path}: failed to fetch {url_label}"]


def _fetch_verified_pinned_base(
    pinned_base: PinnedBase, display_path: str
) -> PinnedBaseFetch:
    """Fetch one pinned base once and verify its SHA-256 digest."""
    content, diagnostics = _fetch_pinned_content(pinned_base.fetch_url, display_path)
    if content is None:
        return PinnedBaseFetch(None, diagnostics)
    actual_sha256 = hashlib.sha256(content).hexdigest()
    if actual_sha256 != pinned_base.expected_sha256:
        return PinnedBaseFetch(
            None,
            [
                (
                    f"{display_path}: SHA-256 mismatch for pinned base URL "
                    f"(expected {pinned_base.expected_sha256}, got {actual_sha256})"
                )
            ],
        )
    return PinnedBaseFetch(content, [])


def _fetch_and_verify_sha256(url: str, expected_sha256: str) -> list[str]:
    """Fetch url and return a diagnostic if its SHA-256 does not match.

    Shares the redirect/size/deadline handling ``check_harness_file`` applies
    to the pinned base URL, applied here to a locked script URL from
    .fullsend/lock.yaml.
    """
    try:
        opener = urllib.request.build_opener(_NoRedirectHandler())
        with opener.open(url, timeout=NETWORK_TIMEOUT_SECONDS) as response:
            response_url = _response_url(response)
            if response_url != url:
                raise _UnexpectedRedirectError(
                    "final response URL is missing or differs from pinned URL"
                )
            content = _read_response_content(response)
    except _UnexpectedRedirectError as error:
        return [str(error)]
    except _ResponseTooLargeError as error:
        return [str(error)]
    except _ResponseReadDeadlineError as error:
        return [str(error)]
    except TimeoutError:
        return ["timed out while fetching pinned URL"]
    except (OSError, http.client.HTTPException):
        return ["failed to fetch pinned URL"]

    actual_sha256 = hashlib.sha256(content).hexdigest()
    if actual_sha256 != expected_sha256:
        diagnostic = (
            "SHA-256 mismatch for pinned URL "
            f"(expected {expected_sha256}, got {actual_sha256})"
        )
        return [diagnostic]
    return []


def _fetch_pinned_base_yaml(
    pinned_base: PinnedBase,
    display_path: str,
    content: bytes | None = None,
) -> tuple[str | None, list[str]]:
    """Fetch, verify, and decode the pinned base YAML.

    ``content`` may be passed when a caller already fetched and verified the
    same pinned URL, so one harness check does not download its base twice.
    """
    if content is None:
        fetch = _fetch_verified_pinned_base(pinned_base, display_path)
        if fetch.content is None:
            return None, fetch.diagnostics
        content = fetch.content
    try:
        return content.decode("utf-8-sig"), []
    except UnicodeDecodeError:
        return None, [f"{display_path}: pinned base URL is not valid UTF-8"]


def _verify_directory_manifest(dependency: dict, dependency_url: str) -> list[str]:
    """Fetch and verify every file in a directory pin's manifest."""
    manifest, diagnostics = _directory_manifest(dependency)
    if diagnostics:
        return diagnostics

    directory_url = dependency_url.rsplit("/", maxsplit=1)[0] + "/"
    for file_path, file_sha256 in manifest.items():
        diagnostics.extend(
            _fetch_and_verify_sha256(directory_url + file_path, file_sha256)
        )
    return diagnostics


def check_harness_lock_online(
    path: Path,
    lock_data: dict | None,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
    coverage: HarnessLockCoverage | None = None,
    base_fetch: PinnedBaseFetch | None = None,
) -> list[str]:
    """Verify each inherited, locked script's exact bytes against its pin.

    Only called once ``check_harness_lock_coverage`` finds no structural
    diagnostics, so the lock entry and dependency shape are already known
    good. The pinned base YAML is read here so declared script paths, including
    validation-loop and overlay scripts, drive lock coverage instead of a
    filename convention.
    """
    if coverage is None:
        coverage = _check_harness_lock_coverage(path, lock_data, harness_root)
        if coverage.diagnostics:
            return coverage.diagnostics
    pinned_base = coverage.pinned_base
    if pinned_base is None:
        return []
    display_path = _display_path(path)
    if base_fetch is not None:
        if base_fetch.content is None:
            return base_fetch.diagnostics
        base_content = base_fetch.content
    else:
        base_content = None
    base_yaml, base_diagnostics = _fetch_pinned_base_yaml(
        pinned_base, display_path, content=base_content
    )
    if base_diagnostics:
        return base_diagnostics
    if yaml is None:
        return [f"{display_path}: PyYAML is required to validate pinned base YAML"]
    try:
        base_data = yaml.safe_load(base_yaml)
    except yaml.YAMLError as error:
        return [f"{display_path}: pinned base is not valid YAML: {error}"]
    declared_fields = collect_base_script_fields(base_data)
    inherited = set(coverage.inherited)
    expected_fields = {
        field: declared_path
        for field, declared_path in declared_fields.items()
        if (field not in INHERITABLE_SCRIPT_FIELDS or field in inherited)
    }
    if not expected_fields:
        return []

    locked_by_field = coverage.locked_by_field
    diagnostics: list[str] = []
    for field, declared_path in expected_fields.items():
        dep = locked_by_field.get(field)
        if not isinstance(dep, dict):
            diagnostics.append(
                f"{display_path}: {LOCK_FILE_PATH.as_posix()} entry for "
                f"{path.stem!r} does not pin inherited {field}; run "
                f"'fullsend lock --update {path.stem}' to pin it"
            )
            continue
        url = dep.get("url")
        dep_path = _locked_dep_path(url)
        if dep_path is None:
            diagnostics.append(
                f"{display_path}: {LOCK_FILE_PATH.as_posix()} entry for "
                f"{path.stem!r} field {field!r} has no pinned HTTPS URL"
            )
            continue
        assert isinstance(url, str)
        expected_path = _base_scaffold_script_path(declared_path, pinned_base.base_path)
        if expected_path is None:
            diagnostics.append(
                f"{display_path}: inherited base script {declared_path!r} for "
                f"field {field!r} cannot be pinned"
            )
            continue
        if dep_path != expected_path:
            diagnostics.append(
                f"{display_path}: {LOCK_FILE_PATH.as_posix()} entry for "
                f"{path.stem!r} field {field!r} pins {dep_path!r}, but the "
                f"inherited base script is {expected_path!r}; run "
                f"'fullsend lock --update {path.stem}' to re-pin it"
            )
            continue
        expected_sha256, dependency_diagnostics = _dependency_script_sha256(
            dep, dep_path
        )
        for diagnostic in dependency_diagnostics:
            diagnostics.append(f"{display_path}: {field}: {diagnostic}")
        if expected_sha256 is None:
            continue
        if dep.get("type") == "directory":
            pin_diagnostics = _verify_directory_manifest(dep, url)
        else:
            pin_diagnostics = _fetch_and_verify_sha256(url, expected_sha256)
        for diagnostic in pin_diagnostics:
            diagnostics.append(f"{display_path}: {field}: {diagnostic}")
    return diagnostics


def check_harness_local_file_references(
    path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> list[str]:
    """Return diagnostics for local file references that do not exist.

    Each of ``agent``, ``pre_script``, ``post_script``, and a local (non-URL)
    ``policy`` top-level scalar may name a file relative to ``.fullsend/``
    (``harness_root.parent``) instead of composing it from a pinned base.
    Fullsend's harness loader resolves these the same way at run time for a
    standalone harness (issue #721): a typo here passes every offline gate
    check silently and is only caught later by ``fullsend lint``/``fullsend
    run``'s ``ValidateFilesExist``. A ``policy:`` value starting with
    ``http://`` or ``https://`` is a remote pinned policy (verified
    elsewhere, e.g. ``check_standalone_sandbox_pin``), not a local path, and
    is skipped. A field that is absent is not reported here -- other checks
    (e.g. ``check_coordinator_privilege_levels``) enforce which fields a
    given harness shape requires. A duplicate top-level declaration of one
    of these fields is diagnosed via ``_parse_top_level_scalar_fields``
    instead of silently keeping the first value (issue #851, observation
    N1). A non-URL value that is an absolute path, or that resolves outside
    ``harness_root.parent`` (e.g. via ``../`` traversal), is rejected before
    its filesystem existence is probed, so this check cannot be used to probe
    for the presence of arbitrary files outside ``.fullsend/`` (issue #851,
    observation N3).
    """
    display_path = _display_path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        return [f"{display_path}: cannot read harness YAML ({type(error).__name__})"]

    parsed = _parse_top_level_scalar_fields(content, _LOCAL_FILE_REFERENCE_FIELDS)
    diagnostics = [f"{display_path}: {diag}" for diag in parsed.diagnostics]
    harness_parent = harness_root.parent
    display_parent = _display_path(harness_parent)
    for key in _LOCAL_FILE_REFERENCE_FIELDS:
        value = parsed.fields.get(key)
        if value is None:
            continue
        if key == "policy" and value.startswith(("http://", "https://")):
            continue
        if Path(value).is_absolute():
            diagnostics.append(
                f"{display_path}: {key} references a path outside "
                f"{display_parent}: {value}"
            )
            continue
        target = harness_parent / value
        try:
            is_contained = target.resolve().is_relative_to(harness_parent.resolve())
        except (OSError, ValueError):
            is_contained = False
        if not is_contained:
            diagnostics.append(
                f"{display_path}: {key} references a path outside "
                f"{display_parent}: {value}"
            )
            continue
        if not target.is_file():
            diagnostics.append(
                f"{display_path}: {key} references a file that does not "
                f"exist: {value} (resolved to {_display_path(target)})"
            )
    return diagnostics


def check_standalone_host_files(
    path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> list[str]:
    """Return diagnostics for standalone harness host_files that do not exist.

    For harness files lacking ``base:`` (approved standalone harnesses such
    as ``protobot-coordinator.yaml``), non-optional ``host_files[].src`` entries
    without runner-side ``${VAR}`` expansion resolve against ``.fullsend/``
    (``harness_root.parent``). If the referenced file is missing, the harness
    loader fails at run time during sandbox preparation before inference starts
    (issue #961). Entries with ``optional: true`` or variable expansion are
    skipped. Harnesses declaring a top-level ``base:`` compose ``host_files``
    against their pinned upstream base release and return no diagnostics here.
    """
    if _has_top_level_base(path):
        return []

    display_path = _display_path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        return [f"{display_path}: cannot read harness YAML ({type(error).__name__})"]

    if yaml is None:
        return [f"{display_path}: PyYAML is required to validate host_files"]

    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError as error:
        return [f"{display_path}: cannot parse harness YAML: {error}"]

    if not isinstance(data, dict) or "base" in data:
        return []

    host_files = data.get("host_files")
    if host_files is None:
        return []

    if not isinstance(host_files, list):
        return [f"{display_path}: host_files must be a list"]

    diagnostics: list[str] = []
    harness_parent = harness_root.parent
    display_parent = _display_path(harness_parent)

    for idx, entry in enumerate(host_files):
        if not isinstance(entry, dict):
            diagnostics.append(f"{display_path}: host_files[{idx}] must be a mapping")
            continue

        if entry.get("optional") in (True, "true", "True"):
            continue

        src = entry.get("src")
        if src is None:
            diagnostics.append(
                f"{display_path}: host_files[{idx}] missing required src"
            )
            continue

        if not isinstance(src, str):
            diagnostics.append(
                f"{display_path}: host_files[{idx}].src must be a string"
            )
            continue

        if not src.strip():
            diagnostics.append(
                f"{display_path}: host_files[{idx}] missing required src"
            )
            continue

        if re.search(r"\$(?:\{[^}]+\}|[A-Za-z_][A-Za-z0-9_]*)", src):
            continue

        src_path = Path(src)
        if src_path.is_absolute():
            diagnostics.append(
                f"{display_path}: host_files[{idx}].src references a path outside "
                f"{display_parent}: {src}"
            )
            continue

        target = harness_parent / src
        try:
            is_contained = target.resolve().is_relative_to(harness_parent.resolve())
        except (OSError, ValueError):
            is_contained = False

        if not is_contained:
            diagnostics.append(
                f"{display_path}: host_files[{idx}].src references a path outside "
                f"{display_parent}: {src}"
            )
            continue

        if not target.is_file():
            diagnostics.append(
                f"{display_path}: host_files[{idx}].src references a file that does not "
                f"exist: {src} (resolved to {_display_path(target)})"
            )

    return diagnostics


def check_coordinator_wif_host_files(
    path: Path,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
) -> list[str]:
    """Validate that the standalone coordinator harness declares every ADR-0006 WIF entry.

    The standalone coordinator harness (``protobot-coordinator.yaml``) must
    deliver its Vertex AI inference credential through Scoped WIF per
    ADR-0006 (docs/decisions/0006-coordinator-inference-credential-boundary.md):
    a static ``env/gcp-vertex.env`` template, the host-side GCP
    service-account credential (``${GOOGLE_APPLICATION_CREDENTIALS}``), and
    the short-lived GitHub-issued OIDC token for the WIF provider audience
    (``${GCP_OIDC_TOKEN_FILE}``). The division of responsibility between the
    two host-files checks is explicit: ``check_standalone_host_files`` covers
    the absent-file shape (issue #961, where ``env/gcp-vertex.env`` was absent
    from disk); ``check_coordinator_wif_host_files`` covers the
    missing-declaration shape (issue #937, where ``host_files`` was omitted
    entirely). This fails closed when any of the three required ``src`` values
    is missing from ``host_files``, regardless of entry order or any additional
    entries present. Harness files other than the standalone coordinator
    (including coordinator harnesses declaring a top-level ``base:`` that
    inherits entries from an upstream base) return no diagnostics.
    """
    if not _is_standalone_harness(path, harness_root=harness_root):
        return []

    display_path = _display_path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        return [f"{display_path}: cannot read harness YAML ({type(error).__name__})"]

    if yaml is None:
        return [f"{display_path}: PyYAML is required to validate host_files"]

    try:
        data = yaml.safe_load(content)
    except yaml.YAMLError as error:
        return [f"{display_path}: cannot parse harness YAML: {error}"]

    if not isinstance(data, dict):
        return [f"{display_path}: harness YAML must be a mapping"]

    host_files = data.get("host_files")
    declared_sources: set[str] = set()
    if isinstance(host_files, list):
        for entry in host_files:
            if not isinstance(entry, dict):
                continue
            src = entry.get("src")
            if isinstance(src, str):
                declared_sources.add(src.strip())

    missing = [
        source
        for source in _REQUIRED_COORDINATOR_WIF_HOST_FILE_SOURCES
        if source not in declared_sources
    ]
    if not missing:
        return []
    return [
        (
            f"{display_path}: host_files is missing required ADR-0006 WIF credential "
            f"entries: {', '.join(missing)}"
        )
    ]


def check_harness_file(
    path: Path,
    online: bool = False,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
    base_fetch: PinnedBaseFetch | None = None,
) -> list[str]:
    """Return file-specific diagnostics for one harness file."""
    display_path = _display_path(path)
    diagnostics: list[str] = []
    try:
        pinned_base = load_pinned_base(path, harness_root=harness_root)
    except HarnessIntegrityError as error:
        diagnostics.append(f"{display_path}: {error}")
        pinned_base = None

    diagnostics.extend(check_review_protected_paths(path, harness_root=harness_root))
    diagnostics.extend(
        check_coordinator_privilege_levels(path, harness_root=harness_root)
    )
    diagnostics.extend(
        check_harness_local_file_references(path, harness_root=harness_root)
    )
    diagnostics.extend(check_standalone_host_files(path, harness_root=harness_root))
    diagnostics.extend(
        check_coordinator_wif_host_files(path, harness_root=harness_root)
    )

    if pinned_base is None or not online:
        return diagnostics

    if base_fetch is None:
        base_fetch = _fetch_verified_pinned_base(pinned_base, display_path)
    diagnostics.extend(base_fetch.diagnostics)
    return diagnostics


_WRAPPER_PIN_PATH = Path(".fullsend") / "scripts" / "pre-fix-branch-sync.sh"
_WRAPPER_TAG = re.compile(r'^UPSTREAM_TAG="(?P<tag>[^"]+)"', re.MULTILINE)
_WRAPPER_SHA256 = re.compile(
    r'^UPSTREAM_SHA256="(?P<sha256>[0-9a-f]{64})"', re.MULTILINE
)
_BASE_TAG = re.compile(r"/fullsend-ai/agents/(?P<tag>v[^/]+)/")
_UPSTREAM_PRE_FIX_URL = (
    "https://raw.githubusercontent.com/fullsend-ai/agents/{tag}/scripts/pre-fix.sh"
)
_UPSTREAM_HARNESS_URL = (
    "https://raw.githubusercontent.com/fullsend-ai/agents/{tag}/harness/{role}.yaml"
)


def _is_missing_wrapper_pin(
    tag_match: re.Match[str] | None, sha_match: re.Match[str] | None
) -> bool:
    """Return True when either wrapper pin field failed to match."""
    return tag_match is None or sha_match is None


def _read_pin_script(
    path: Path, display_path: str, kind: str
) -> tuple[str | None, list[str]]:
    """Return ``(content, diagnostics)`` for one pin script.

    *kind* names the script in the diagnostic (for example ``"wrapper"``
    or ``"guard"``). ``diagnostics`` is empty when *content* is not
    ``None``.
    """
    try:
        return path.read_text(encoding="utf-8"), []
    except (OSError, UnicodeDecodeError) as error:
        message = f"{display_path}: cannot read {kind} script ({type(error).__name__})"
        return None, [message]


def check_branch_sync_pin(
    repo_root: Path = REPO_ROOT, online: bool = False
) -> list[str]:
    """Check the branch-sync wrapper's pin against the fix harness base.

    Offline, the wrapper's ``UPSTREAM_TAG`` must equal the tag in the
    ``fix.yaml`` ``base:`` URL. Online, the wrapper's ``UPSTREAM_SHA256``
    must equal the digest of the upstream ``pre-fix.sh`` at that tag, because
    a stale digest passes every local test and fails the first live run.
    """
    wrapper = repo_root / _WRAPPER_PIN_PATH
    if not wrapper.is_file():
        return []
    display_path = _display_path(wrapper)
    content, diagnostics = _read_pin_script(wrapper, display_path, "wrapper")
    if content is None:
        return diagnostics
    tag_match = _WRAPPER_TAG.search(content)
    sha_match = _WRAPPER_SHA256.search(content)
    if _is_missing_wrapper_pin(tag_match, sha_match):
        return [f"{display_path}: missing UPSTREAM_TAG or UPSTREAM_SHA256 pin"]
    tag = tag_match.group("tag")

    harness = repo_root / HARNESS_DIRECTORY / "fix.yaml"
    try:
        pinned_base = load_pinned_base(harness, harness_root=harness.parent)
    except HarnessIntegrityError as error:
        return [f"{_display_path(harness)}: {error}"]
    base_tag = _BASE_TAG.search(pinned_base.fetch_url) if pinned_base else None
    if base_tag is None:
        return [f"{_display_path(harness)}: no pinned base tag to compare with"]
    if base_tag.group("tag") != tag:
        message = (
            f"{display_path}: UPSTREAM_TAG {tag} differs from the "
            f"{_display_path(harness)} base tag {base_tag.group('tag')}"
        )
        return [message]

    if not online:
        return []
    fetched, diagnostics = _fetch_pinned_content(
        _UPSTREAM_PRE_FIX_URL.format(tag=tag), display_path
    )
    if fetched is None:
        return diagnostics
    actual_sha256 = hashlib.sha256(fetched).hexdigest()
    if actual_sha256 != sha_match.group("sha256"):
        message = (
            f"{display_path}: UPSTREAM_SHA256 mismatch for pre-fix.sh at {tag} "
            f"(expected {sha_match.group('sha256')}, got {actual_sha256})"
        )
        return [message]
    return []


_GUARD_PIN_PATH = Path(".fullsend") / "scripts" / "pre-coordinator-guard.sh"
# Guard kind -> (digest variable, upstream script) for each guarded harness.
_GUARD_UPSTREAMS = {
    "triage": ("TRIAGE_SHA256", "pre-triage.sh"),
    "code": ("CODE_SHA256", "pre-code.sh"),
}
_UPSTREAM_SCRIPT_URL = (
    "https://raw.githubusercontent.com/fullsend-ai/agents/{tag}/scripts/{name}"
)


def _locked_pre_script_sha256(lock_data: dict | None, role: str) -> str | None:
    """Return the locked ``pre_script`` digest of one harness, if recorded."""
    harnesses = (lock_data or {}).get("harnesses")
    entry = harnesses.get(role) if isinstance(harnesses, dict) else None
    dependencies = entry.get("dependencies") if isinstance(entry, dict) else None
    for dependency in dependencies if isinstance(dependencies, list) else []:
        if isinstance(dependency, dict) and dependency.get("field") == "pre_script":
            digest = dependency.get("sha256")
            return digest if isinstance(digest, str) else None
    return None


def _is_missing_guard_pin(
    tag_match: re.Match[str] | None, digests: dict[str, str]
) -> bool:
    """Return True when the guard tag or any upstream SHA256 pin is missing."""
    return tag_match is None or len(digests) != len(_GUARD_UPSTREAMS)


def _guard_tag_diagnostics(repo_root: Path, display_path: str, tag: str) -> list[str]:
    """Compare the guard tag with the base tag of each guarded harness."""
    diagnostics: list[str] = []
    for role in _GUARD_UPSTREAMS:
        harness = repo_root / HARNESS_DIRECTORY / f"{role}.yaml"
        try:
            pinned_base = load_pinned_base(harness, harness_root=harness.parent)
        except HarnessIntegrityError as error:
            diagnostics.append(f"{_display_path(harness)}: {error}")
            continue
        base_tag = _BASE_TAG.search(pinned_base.fetch_url) if pinned_base else None
        if base_tag is None:
            diagnostics.append(
                f"{_display_path(harness)}: no pinned base tag to compare with"
            )
        elif base_tag.group("tag") != tag:
            diagnostics.append(
                f"{display_path}: UPSTREAM_TAG {tag} differs from the "
                f"{_display_path(harness)} base tag {base_tag.group('tag')}"
            )
    return diagnostics


def check_coordinator_guard_pin(
    repo_root: Path = REPO_ROOT, online: bool = False
) -> list[str]:
    """Check the coordinator guard's upstream pins for triage and code.

    Offline, ``UPSTREAM_TAG`` must equal the ``base:`` tag of ``triage.yaml``
    and ``code.yaml``, and each digest must equal the ``pre_script`` digest in
    ``.fullsend/lock.yaml``. Online, each digest must equal the digest of the
    upstream script at that tag, because a stale digest passes every local
    test and then fails every triage and code run.
    """
    guard = repo_root / _GUARD_PIN_PATH
    if not guard.is_file():
        return []
    display_path = _display_path(guard)
    content, diagnostics = _read_pin_script(guard, display_path, "guard")
    if content is None:
        return diagnostics
    tag_match = _WRAPPER_TAG.search(content)
    digests: dict[str, str] = {}
    for role, (variable, _name) in _GUARD_UPSTREAMS.items():
        found = re.search(
            rf'^{variable}="(?P<sha256>[0-9a-f]{{64}})"', content, re.MULTILINE
        )
        if found is not None:
            digests[role] = found.group("sha256")
    if _is_missing_guard_pin(tag_match, digests):
        return [f"{display_path}: missing UPSTREAM_TAG or upstream SHA256 pin"]
    tag = tag_match.group("tag")

    diagnostics = _guard_tag_diagnostics(repo_root, display_path, tag)
    if diagnostics:
        return diagnostics

    try:
        lock_data = load_lock_file(repo_root)
    except LockFileError as error:
        return [f"{display_path}: {error}"]
    for role, digest in digests.items():
        locked = _locked_pre_script_sha256(lock_data, role)
        if locked is not None and locked != digest:
            diagnostics.append(
                f"{display_path}: {_GUARD_UPSTREAMS[role][0]} {digest} differs "
                f"from the {role} pre_script digest {locked} in "
                f"{LOCK_FILE_PATH.as_posix()}"
            )
    if diagnostics or not online:
        return diagnostics

    for role, (variable, name) in _GUARD_UPSTREAMS.items():
        fetched, fetch_diagnostics = _fetch_pinned_content(
            _UPSTREAM_SCRIPT_URL.format(tag=tag, name=name), display_path
        )
        if fetched is None:
            diagnostics.extend(fetch_diagnostics)
            continue
        actual_sha256 = hashlib.sha256(fetched).hexdigest()
        if actual_sha256 != digests[role]:
            diagnostics.append(
                f"{display_path}: {variable} mismatch for {name} at {tag} "
                f"(expected {digests[role]}, got {actual_sha256})"
            )
    return diagnostics


def _top_level_pin_entries(
    content: str, line_pattern: re.Pattern[str]
) -> list[tuple[int, str]]:
    """Return ``(line_number, raw_value)`` for each matching top-level line."""
    entries: list[tuple[int, str]] = []
    for line_number, line in enumerate(content.splitlines(), start=1):
        match = line_pattern.fullmatch(line)
        if match is not None:
            entries.append((line_number, match.group("value")))
    return entries


def _decode_standalone_scalar(raw_value: str) -> str:
    """Decode one one-line YAML scalar (plain, single-, or double-quoted)."""
    value = raw_value.strip()
    if not value:
        raise HarnessIntegrityError("empty value")
    if value.startswith('"'):
        try:
            decoded, end = json.JSONDecoder().raw_decode(value)
        except json.JSONDecodeError as error:
            raise HarnessIntegrityError("malformed double-quoted value") from error
        suffix = value[end:].strip()
        if suffix and not suffix.startswith("#"):
            raise HarnessIntegrityError("value must be one YAML scalar")
        if not isinstance(decoded, str):
            raise HarnessIntegrityError("value must be a string")
        return decoded
    if value.startswith("'"):
        match = re.fullmatch(r"'((?:[^']|'')*)'[ \t]*(?:#.*)?$", value)
        if match is None:
            raise HarnessIntegrityError("malformed single-quoted value")
        return match.group(1).replace("''", "'")
    plain = re.split(r"[ \t]+#", value, maxsplit=1)[0].strip()
    if not plain:
        raise HarnessIntegrityError("empty value")
    return plain


def _standalone_required_scalar(
    content: str,
    line_pattern: re.Pattern[str],
    display_path: str,
    key: str,
) -> tuple[str | None, list[str]]:
    """Read one required top-level scalar; return it or one diagnostic."""
    entries = _top_level_pin_entries(content, line_pattern)
    if not entries:
        return None, [f"{display_path}: missing top-level {key} entry"]
    if len(entries) > 1:
        line_numbers = ", ".join(str(line) for line, _ in entries)
        return None, [
            f"{display_path}: duplicate top-level {key} entries on lines {line_numbers}"
        ]
    try:
        return _decode_standalone_scalar(entries[0][1]), []
    except HarnessIntegrityError as error:
        return None, [f"{display_path}: malformed top-level {key} entry ({error})"]


def _image_reference(image: str) -> str | None:
    """Return the full ``repo@sha256:<hex>`` reference, or None if malformed.

    The repository part must be non-empty and contain no whitespace; the
    digest must be 64 lowercase hex characters.
    """
    repository, separator, digest = image.rpartition("@sha256:")
    if (
        not separator
        or not repository
        or any(character.isspace() for character in repository)
        or _LOCK_SHA256.fullmatch(digest) is None
    ):
        return None
    return image


def _check_standalone_policy_pin(
    policy: str, expected_sha256: str, display_path: str
) -> list[str]:
    """Fetch the bare policy URL and compare its SHA-256 digest."""
    bare_policy_url = policy[: policy.rfind("#")]
    fetched, diagnostics = _fetch_pinned_content(
        bare_policy_url, display_path, url_label="pinned policy URL"
    )
    if fetched is None:
        return diagnostics
    actual_sha256 = hashlib.sha256(fetched).hexdigest()
    if actual_sha256 != expected_sha256:
        message = (
            f"{display_path}: policy SHA-256 mismatch for pinned policy URL "
            f"(expected {expected_sha256}, got {actual_sha256})"
        )
        return [message]
    return []


def _check_standalone_image_pin(
    tag: str, role: str, pinned_image: str, display_path: str
) -> list[str]:
    """Compare the standalone image reference against the upstream harness."""
    upstream_url = _UPSTREAM_HARNESS_URL.format(tag=tag, role=role)
    upstream, diagnostics = _fetch_pinned_content(
        upstream_url, display_path, url_label="upstream harness"
    )
    if upstream is None:
        return diagnostics
    if yaml is None:
        message = (
            f"{display_path}: PyYAML is required to parse upstream "
            f"harness {upstream_url}"
        )
        return [message]
    try:
        data = yaml.safe_load(upstream)
    except yaml.YAMLError as error:
        return [
            (
                f"{display_path}: upstream harness {upstream_url} "
                f"is not valid YAML ({error})"
            )
        ]
    upstream_image = data.get("image") if isinstance(data, dict) else None
    upstream_reference = (
        _image_reference(upstream_image) if isinstance(upstream_image, str) else None
    )
    if upstream_reference is None:
        message = (
            f"{display_path}: upstream harness {upstream_url} "
            "has no top-level image digest"
        )
        return [message]
    if upstream_reference != pinned_image:
        message = (
            f"{display_path}: sandbox image digest does not match "
            f"fullsend-ai/agents {tag} harness/{role}.yaml "
            f"(pinned {pinned_image}, expected {upstream_reference})"
        )
        return [message]
    return []


def _standalone_pin_scalars(
    content: str, display_path: str
) -> tuple[tuple[str, str, str] | None, list[str]]:
    """Read the required role, policy, and image scalars from one harness."""
    role, role_diagnostics = _standalone_required_scalar(
        content, _STANDALONE_ROLE_LINE, display_path, "role"
    )
    policy, policy_diagnostics = _standalone_required_scalar(
        content, _STANDALONE_POLICY_LINE, display_path, "policy"
    )
    image, image_diagnostics = _standalone_required_scalar(
        content, _STANDALONE_IMAGE_LINE, display_path, "image"
    )
    diagnostics = [*role_diagnostics, *policy_diagnostics, *image_diagnostics]
    if diagnostics:
        return None, diagnostics
    assert role is not None and policy is not None and image is not None
    return (role, policy, image), []


def _standalone_pin_value_diagnostics(
    role: str, policy: str, image: str, display_path: str
) -> tuple[list[str], str | None, re.Match[str] | None]:
    """Validate the decoded pin values of one standalone harness."""
    diagnostics: list[str] = []
    pinned_image = _image_reference(image)
    if pinned_image is None:
        diagnostics.append(
            f"{display_path}: malformed top-level image entry "
            "(expected a repo@sha256:<64 lowercase hex> reference)"
        )
    if role in {"", ".", ".."} or _SAFE_PATH_SEGMENT.fullmatch(role) is None:
        diagnostics.append(f"{display_path}: malformed top-level role entry")
    policy_match = _POLICY_TAG.fullmatch(policy)
    if policy_match is None:
        diagnostics.append(
            f"{display_path}: malformed top-level policy entry (expected "
            "https://raw.githubusercontent.com/fullsend-ai/agents/vX.Y.Z"
            "/policies/base.yaml#sha256=<64 lowercase hex>)"
        )
    return diagnostics, pinned_image, policy_match


def _check_standalone_sandbox_pin_file(path: Path) -> list[str]:
    """Check one standalone harness against the pinned upstream release."""
    display_path = _display_path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        return [f"{display_path}: cannot read harness YAML ({type(error).__name__})"]

    scalars, diagnostics = _standalone_pin_scalars(content, display_path)
    if scalars is None:
        return diagnostics
    role, policy, image = scalars

    diagnostics, pinned_image, policy_match = _standalone_pin_value_diagnostics(
        role, policy, image, display_path
    )
    if diagnostics:
        return diagnostics
    assert policy_match is not None and pinned_image is not None

    tag = policy_match.group("tag")
    diagnostics.extend(
        _check_standalone_policy_pin(policy, policy_match.group("sha256"), display_path)
    )
    diagnostics.extend(
        _check_standalone_image_pin(tag, role, pinned_image, display_path)
    )
    return diagnostics


def _has_top_level_base(path: Path) -> bool:
    """Return True when the harness file declares a top-level ``base:``.

    A name-gated standalone harness that carries a top-level ``base:`` pin is
    base-backed, not standalone; ``check_harness_file`` treats it that way.
    The line scan mirrors ``parse_pinned_base_from_content`` (quoted keys
    included, so they cannot bypass the exemption); the parseable-YAML check
    catches equivalent spellings such as flow style or a merge key. A file
    whose YAML cannot be parsed is still checked as standalone; the YAML
    error itself is reported by ``check_harness_files``.
    """
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        # Unreadable: keep the file in the standalone set so the read
        # error is reported there.
        return False
    for line in content.splitlines():
        if _BASE_KEY_CANDIDATE.match(line):
            return True
    try:
        return bool(_parsed_yaml_has_base(content))
    except HarnessIntegrityError:
        return False


def _harness_base_tags(repo_root: Path) -> set[str]:
    """Return the tags pinned by the other harnesses' base URLs.

    Only non-standalone harness files pin a ``base:`` URL; their shared
    release tag is the release the repository's harnesses were upgraded
    to. Returns an empty set when no base tag exists, and the full set
    when the files disagree.
    """
    harness_root = repo_root / HARNESS_DIRECTORY
    tags: set[str] = set()
    for path in discover_harness_files(repo_root):
        if _is_standalone_harness(path, harness_root=harness_root):
            continue
        try:
            pinned_base = load_pinned_base(path, harness_root=harness_root)
        except HarnessIntegrityError:
            # A malformed base is reported by check_harness_files; skip it here.
            continue
        if pinned_base is None:
            continue
        match = _BASE_TAG.search(pinned_base.fetch_url)
        if match is not None:
            tags.add(match.group("tag"))
    return tags


def _standalone_policy_tag(path: Path) -> str | None:
    """Return the policy tag pinned by one standalone harness, or None."""
    display_path = _display_path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return None
    policy, diagnostics = _standalone_required_scalar(
        content, _STANDALONE_POLICY_LINE, display_path, "policy"
    )
    if diagnostics:
        return None
    match = _POLICY_TAG.fullmatch(policy)
    return match.group("tag") if match is not None else None


def check_standalone_sandbox_pin(
    repo_root: Path = REPO_ROOT, online: bool = False
) -> list[str]:
    """Check standalone harness pins against the pinned upstream release.

    The pinned ``fullsend-ai/agents`` release is the source of truth, not
    upstream ``DefaultSandboxImage``. A name-gated harness that declares a
    top-level ``base:`` pin is base-backed, not standalone, and is not
    checked here. Offline, this check verifies nothing and
    makes no network call. Online, the standalone harness's ``image:`` digest
    must equal the digest declared by the upstream ``harness/<role>.yaml`` at
    the tag pinned in its ``policy:`` URL, and the ``policy:`` URL's
    ``#sha256=`` fragment must equal the SHA-256 of the upstream
    ``policies/base.yaml`` at that tag. The standalone ``policy:`` tag must
    also equal the tag in the other harness files' ``base:`` URLs, because a
    partial upgrade leaves the standalone harness on the old release. When
    the non-standalone harness files pin different tags, one diagnostic is
    emitted and the per-file tag comparison is skipped.
    """
    harness_root = repo_root / HARNESS_DIRECTORY
    standalone = [
        path
        for path in discover_harness_files(repo_root)
        if _is_standalone_harness(path, harness_root=harness_root)
    ]
    if not standalone or not online:
        return []
    base_tags = _harness_base_tags(repo_root)
    base_tag: str | None = None
    diagnostics: list[str] = []
    if len(base_tags) > 1:
        diagnostics.append(
            f"{HARNESS_DIRECTORY.as_posix()}: harness base tags disagree "
            f"({', '.join(sorted(base_tags))})"
        )
    elif len(base_tags) == 1:
        base_tag = next(iter(base_tags))
    for path in standalone:
        diagnostics.extend(_check_standalone_sandbox_pin_file(path))
        if base_tag is None:
            continue
        tag = _standalone_policy_tag(path)
        if tag is not None and tag != base_tag:
            display_path = _display_path(path)
            diagnostics.append(
                f"{display_path}: policy tag {tag} does not match "
                f"harness base tag {base_tag}"
            )
    return diagnostics


def discover_harness_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Return YAML harness files inside the configured harness directory."""
    directory = repo_root / HARNESS_DIRECTORY
    return sorted((*directory.rglob("*.yaml"), *directory.rglob("*.yml")))


def check_harness_files(
    files: Iterable[Path],
    online: bool = False,
    harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY,
    lock_data: dict | None = None,
    lock_error: str | None = None,
) -> list[str]:
    """Validate each harness file and collect all diagnostics.

    lock_error, when set, reports a problem loading .fullsend/lock.yaml once
    rather than once per harness file; lock_data stays None in that case, so
    per-file lock-coverage diagnostics still fire (treating the lock as
    absent), rather than silently skipping lock enforcement.
    """
    diagnostics: list[str] = []
    if lock_error is not None:
        diagnostics.append(lock_error)
    for path in sorted(files):
        display_path = _display_path(path)
        base_fetch = None
        if online:
            try:
                pinned_base = load_pinned_base(path, harness_root=harness_root)
            except HarnessIntegrityError:
                pinned_base = None
            if pinned_base is not None:
                base_fetch = _fetch_verified_pinned_base(pinned_base, display_path)
        harness_diagnostics = check_harness_file(
            path,
            online=online,
            harness_root=harness_root,
            base_fetch=base_fetch,
        )
        diagnostics.extend(harness_diagnostics)
        coverage = _check_harness_lock_coverage(
            path, lock_data, harness_root=harness_root, lock_error=lock_error
        )
        diagnostics.extend(coverage.diagnostics)
        if online and not harness_diagnostics and not coverage.diagnostics:
            diagnostics.extend(
                check_harness_lock_online(
                    path,
                    lock_data,
                    harness_root=harness_root,
                    coverage=coverage,
                    base_fetch=base_fetch,
                )
            )
    return diagnostics


def _ci_is_enabled() -> bool:
    """Return whether the environment explicitly enables online CI checks.

    ``ci_is_enabled`` is imported here, not at module import time, like
    ``scripts/lint.py``'s ``_load_config``'s PyYAML import: deferring it means
    a bare import of ``ci`` does not have to resolve from this module's own
    directory when it is reached as ``scripts.check_harness_integrity`` rather
    than run directly -- it resolves instead via the entry script's base
    directory fallback (ADR-0005), not because deferring hides the import from
    the gate-invariant checker's scanner, which inspects a reached dependency's
    imports at every nesting depth.
    """
    try:
        from ci import ci_is_enabled
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.ci import ci_is_enabled
    return ci_is_enabled()


def _file_needs_taxonomy(
    path: Path, harness_root: Path = REPO_ROOT / HARNESS_DIRECTORY
) -> bool:
    """Return True if path is a review harness or references REVIEW_PROTECTED_PATHS."""
    try:
        content = path.read_text(encoding="utf-8-sig", errors="ignore")
    except (OSError, UnicodeError):
        # Treat unreadable files conservatively so taxonomy integrity runs;
        # check_harness_files will report the read diagnostic.
        return True
    try:
        if _is_review_harness(path, content, harness_root=harness_root):
            return True
    except HarnessIntegrityError:
        return True
    return _REVIEW_PROTECTED_PATHS_KEY in content


def main(argv: list[str] | None = None) -> int:
    """Validate all configured harness files using the selected mode."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help="positional file arguments are accepted and ignored for CLI compatibility with sibling check scripts",
    )
    online_group = parser.add_mutually_exclusive_group()
    online_group.add_argument(
        "--online",
        action="store_true",
        help="fetch each pinned raw file and verify its exact SHA-256 digest",
    )
    online_group.add_argument(
        "--online-if-ci",
        action="store_true",
        help="verify hashes online only when CI is set to true",
    )
    args = parser.parse_args(argv)
    online = args.online or (args.online_if_ci and _ci_is_enabled())

    files = discover_harness_files(REPO_ROOT)
    if not files:
        print(
            f"ERROR: no YAML harness files found in {HARNESS_DIRECTORY}",
            file=sys.stderr,
        )
        return 1

    needs_taxonomy = any(
        _file_needs_taxonomy(path, harness_root=REPO_ROOT / HARNESS_DIRECTORY)
        for path in files
    )
    if needs_taxonomy:
        taxonomy_diagnostics = check_taxonomy_integrity()
        if taxonomy_diagnostics:
            for diagnostic in taxonomy_diagnostics:
                print(f"ERROR: {diagnostic}", file=sys.stderr)
            return 1

    lock_data: dict | None = None
    lock_error: str | None = None
    try:
        lock_data = load_lock_file(REPO_ROOT)
    except LockFileError as error:
        lock_error = str(error)

    diagnostics = check_harness_files(
        files,
        online=online,
        harness_root=REPO_ROOT / HARNESS_DIRECTORY,
        lock_data=lock_data,
        lock_error=lock_error,
    )
    diagnostics.extend(check_branch_sync_pin(REPO_ROOT, online=online))
    diagnostics.extend(check_coordinator_guard_pin(REPO_ROOT, online=online))
    diagnostics.extend(check_standalone_sandbox_pin(REPO_ROOT, online=online))

    agent_files = discover_agent_files(REPO_ROOT)
    diagnostics.extend(
        check_agent_files(agent_files, harness_root=REPO_ROOT / HARNESS_DIRECTORY)
    )
    if diagnostics:
        for diagnostic in diagnostics:
            print(f"ERROR: {diagnostic}", file=sys.stderr)
        return 1

    validation_mode = "online integrity" if online else "offline structure"
    print(f"Validated {len(files)} harness file(s) ({validation_mode}).")
    if agent_files:
        print(f"Validated {len(agent_files)} agent definition file(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
