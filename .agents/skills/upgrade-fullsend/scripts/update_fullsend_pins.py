#!/usr/bin/env python3
"""Update Fullsend harness hashes, branch-sync wrapper pins, standalone harness image and policy pins, reusable workflow commit pins, and doc commit references."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import re
import stat
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

AGENTS_RAW_BASE = "https://raw.githubusercontent.com/fullsend-ai/agents"
FULLSEND_REPOSITORY = "fullsend-ai/fullsend"
FULLSEND_GIT_URL = "https://github.com/fullsend-ai/fullsend.git"
VERSION_PATTERN = re.compile(
    r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
)
HARNESS_PIN_PATTERN = re.compile(
    r"(?m)^[ \t]*base:[ \t]*[\"']?"
    r"(?P<pin>https://raw\.githubusercontent\.com/fullsend-ai/agents/"
    r"v[^/\s\"']+/(?P<path>harness/[^#\s\"']+\.ya?ml)"
    r"#sha256=(?P<sha>[0-9A-Fa-f]{64}))"
)
WORKFLOW_PIN_PATTERN = re.compile(
    r"(?m)^(?P<line_prefix>[ \t]*uses:[ \t]*)"
    r"(?P<quote>['\"]?)"
    r"(?P<prefix>fullsend-ai/fullsend/\.github/workflows/"
    r"reusable-[A-Za-z0-9_.-]+\.ya?ml@)"
    r"(?P<sha>[0-9A-Fa-f]{40})"
    r"(?P=quote)"
    r"(?:(?P<sep>[ \t]+#[ \t]*)(?P<tag>v[^\s]+))?"
)
STANDALONE_IMAGE_PATTERN = re.compile(
    r"(?m)^image:[ \t]*(?P<quote>[\"']?)"
    r"(?P<image>ghcr\.io/fullsend-ai/fullsend-sandbox@sha256:[0-9A-Fa-f]{64})"
    r"(?P=quote)(?=[ \t]*(?:#.*)?\r?$)"
)
STANDALONE_POLICY_PATTERN = re.compile(
    r"(?m)^policy:[ \t]*(?P<quote>[\"']?)"
    r"(?P<url>https://raw\.githubusercontent\.com/fullsend-ai/agents/"
    r"v[^/\s\"']+/policies/base\.yaml#sha256=[0-9A-Fa-f]{64})"
    r"(?P=quote)(?=[ \t]*(?:#.*)?\r?$)"
)
# Mirrors scripts/check_harness_integrity.py `_WRAPPER_TAG` and `_WRAPPER_SHA256`.
WRAPPER_PIN_PATH = Path(".fullsend") / "scripts" / "pre-fix-branch-sync.sh"
WRAPPER_TAG_PATTERN = re.compile(r'(?m)^UPSTREAM_TAG="(?P<tag>[^"]+)"')
WRAPPER_SHA256_PATTERN = re.compile(r'(?m)^UPSTREAM_SHA256="(?P<sha>[0-9a-f]{64})"')
TOP_LEVEL_BASE_PATTERN = re.compile(r"(?m)^base:")
TOP_LEVEL_IMAGE_PATTERN = re.compile(r"(?m)^image:")
TOP_LEVEL_POLICY_PATTERN = re.compile(r"(?m)^policy:")
STANDALONE_ROLE_PATTERN = re.compile(
    r"(?m)^role:[ \t]*[\"']?(?P<role>[A-Za-z0-9_.-]+)[\"']?"
    r"(?=[ \t]*(?:#.*)?\r?$)"
)
# Mirrors scripts/check_harness_integrity.py `_SAFE_PATH_SEGMENT`.
_SAFE_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")
DOC_BLOB_SHA_PATTERN = re.compile(
    r"(?P<prefix>https://github\.com/fullsend-ai/fullsend/blob/)"
    r"(?P<sha>[0-9A-Fa-f]{40})"
    r"(?P<suffix>/\.github/workflows/)"
)
DOC_INLINE_SHA_PATTERN = re.compile(
    r"`(?P<sha>[0-9A-Fa-f]{40})`"
    r"(?P<between>[ \t]*\([ \t]*)"
    r"(?P<tag>v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)"
    r"(?P<after>[ \t]*\))"
)
DOC_INLINE_CONTEXT_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_.-])fullsend-ai/fullsend(?![A-Za-z0-9_.-])"
)
PARAGRAPH_BOUNDARY_PATTERN = re.compile(r"\r?\n[ \t]*\r?\n")

NETWORK_READ_DEADLINE_SECONDS = 30
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
RESPONSE_READ_CHUNK_BYTES = 64 * 1024


class UpdateError(RuntimeError):
    """A user-actionable failure while resolving or preparing pins."""


class _UnexpectedRedirectError(ValueError):
    """A Fullsend release response attempted a redirect."""


class _ResponseTooLargeError(ValueError):
    """A Fullsend release response exceeds the configured size limit."""


class _ResponseReadDeadlineError(TimeoutError):
    """Reading a Fullsend release response exceeded its total deadline."""


class _NoRedirectHandler(HTTPRedirectHandler):
    """Reject redirects before urllib can request their target URLs."""

    def redirect_request(
        self,
        request: Request,
        response: object,
        code: int,
        message: str,
        headers: object,
        new_url: str,
    ) -> Request | None:
        raise _UnexpectedRedirectError(
            "redirect rejected while fetching Fullsend release content"
        )


@dataclass(frozen=True)
class Replacement:
    path: Path
    old: str
    new: str


@dataclass(frozen=True)
class FilePlan:
    path: Path
    original: bytes
    updated: bytes
    replacements: tuple[Replacement, ...]


def normalize_version(value: str) -> str:
    version = value if value.startswith("v") else f"v{value}"
    if not VERSION_PATTERN.fullmatch(version):
        raise UpdateError(
            f"invalid version {value!r}; expected a release such as v0.44.0"
        )
    return version


def _set_response_socket_timeout(response: object, timeout: float) -> None:
    """Keep each response-body read within its operation and total deadlines."""
    response_stream = getattr(response, "fp", None)
    raw_stream = getattr(response_stream, "raw", None)
    response_socket = getattr(raw_stream, "_sock", None)
    if response_socket is not None:
        response_socket.settimeout(timeout)


def _read_response_content(response: object, timeout: float) -> bytes:
    """Read a bounded release response incrementally under a total deadline."""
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
                f"response read exceeded the "
                f"{NETWORK_READ_DEADLINE_SECONDS}-second deadline"
            )
        _set_response_socket_timeout(response, min(timeout, remaining))
        chunk = response_reader(
            min(RESPONSE_READ_CHUNK_BYTES, MAX_RESPONSE_BYTES + 1 - size)
        )
        if monotonic() > deadline:
            raise _ResponseReadDeadlineError(
                f"response read exceeded the "
                f"{NETWORK_READ_DEADLINE_SECONDS}-second deadline"
            )
        if not chunk:
            break
        size += len(chunk)
        if size > MAX_RESPONSE_BYTES:
            raise _ResponseTooLargeError(
                f"release response exceeds the {MAX_RESPONSE_BYTES}-byte limit"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _response_url(response: object) -> str | None:
    """Return the final response URL when the response exposes it."""
    geturl = getattr(response, "geturl", None)
    if callable(geturl):
        url = geturl()
    else:
        url = getattr(response, "url", None)
    return url if isinstance(url, str) else None


def fetch_bytes(url: str, timeout: float) -> bytes:
    if not url.startswith("https://"):
        raise UpdateError("refusing to fetch a non-HTTPS URL")

    request = Request(url, headers={"User-Agent": "upgrade-fullsend"})
    try:
        opener = build_opener(_NoRedirectHandler())
        with opener.open(request, timeout=timeout) as response:
            if _response_url(response) != url:
                raise _UnexpectedRedirectError(
                    "final response URL is missing or differs from requested HTTPS URL"
                )
            return _read_response_content(response, timeout)
    except HTTPError as exc:
        raise UpdateError(f"failed to fetch {url}: HTTP {exc.code}") from exc
    except URLError as exc:
        raise UpdateError(f"failed to fetch {url}: {exc.reason}") from exc
    except (
        _UnexpectedRedirectError,
        _ResponseTooLargeError,
        _ResponseReadDeadlineError,
    ) as exc:
        raise UpdateError(f"failed to fetch {url}: {exc}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise UpdateError(f"failed to fetch {url}: {exc}") from exc


def resolve_workflow_sha(version: str, timeout: float) -> str:
    tag_ref = f"refs/tags/{version}"
    peeled_ref = f"{tag_ref}^{{}}"
    try:
        result = subprocess.run(
            ["git", "ls-remote", FULLSEND_GIT_URL, tag_ref, peeled_ref],
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise UpdateError(
            "git is required to resolve the Fullsend release tag"
        ) from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or "unknown git error"
        raise UpdateError(
            f"failed to resolve {version} from {FULLSEND_GIT_URL}: {detail}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError(
            f"timed out resolving {version} from {FULLSEND_GIT_URL}"
        ) from exc

    tag_sha: str | None = None
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) != 2:
            continue
        sha, ref = fields
        if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            continue
        if ref == peeled_ref:
            return sha.lower()
        if ref == tag_ref:
            tag_sha = sha.lower()

    if tag_sha is None:
        raise UpdateError(
            f"Fullsend release tag {version} was not found at {FULLSEND_GIT_URL}"
        )
    return tag_sha


def resolve_target(root: Path, raw_path: str) -> Path:
    path = Path(raw_path)
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise UpdateError(f"target path escapes repository root: {raw_path}") from exc
    if not path.is_file():
        raise UpdateError(f"target file does not exist: {path}")
    return path


def discover_targets(
    root: Path, explicit: Sequence[str] | None, kind: str
) -> list[Path]:
    if explicit:
        targets = sorted({resolve_target(root, value) for value in explicit})
        if kind == "doc":
            decisions_directory = (root / "docs" / "decisions").resolve()
            for target in targets:
                if target.resolve().is_relative_to(decisions_directory):
                    raise UpdateError(
                        f"cannot rewrite architecture decision records under docs/decisions/: {target}"
                    )
        return targets

    if kind == "harness":
        directory = root / ".fullsend" / "harness"
        patterns: tuple[str, ...] = ("*.yaml", "*.yml")
        recursive = False
    elif kind == "doc":
        directory = root / "docs"
        patterns = ("*.md",)
        recursive = True
    else:
        directory = root / ".github" / "workflows"
        patterns = ("*.yaml", "*.yml")
        recursive = False
    if not directory.is_dir():
        if kind == "doc":
            # Documentation references are optional: most repositories have
            # no docs/ tree that mentions Fullsend commit pins.
            return []
        raise UpdateError(f"could not find Fullsend {kind} directory: {directory}")
    resolved_directory = directory.resolve()
    try:
        resolved_directory.relative_to(root)
    except ValueError as exc:
        raise UpdateError(
            f"target directory escapes repository root: {directory}"
        ) from exc
    glob = resolved_directory.rglob if recursive else resolved_directory.glob
    decisions_directory = (resolved_directory / "decisions").resolve()
    return sorted(
        {
            resolve_target(root, str(path))
            for pattern in patterns
            for path in glob(pattern)
            if path.is_file()
            and not (
                kind == "doc" and path.resolve().is_relative_to(decisions_directory)
            )
        }
    )


def read_utf8(path: Path) -> tuple[bytes, str]:
    original = path.read_bytes()
    try:
        # Decode with utf-8-sig so a leading BOM does not hide the first
        # line from the anchored (?m)^ patterns. This matches the checker,
        # which also decodes with utf-8-sig. A rewrite drops the BOM.
        return original, original.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UpdateError(f"target is not valid UTF-8: {path}") from exc


def update_harness_file(
    path: Path,
    version: str,
    digest_cache: dict[str, str],
    timeout: float,
) -> FilePlan | None:
    original, text = read_utf8(path)
    matches = list(HARNESS_PIN_PATTERN.finditer(text))
    if not matches:
        return None

    updated_text = text
    replacements: list[Replacement] = []
    for match in reversed(matches):
        relative_path = match.group("path")
        if not re.fullmatch(r"harness/[A-Za-z0-9_.-]+\.ya?ml", relative_path):
            raise UpdateError(
                f"unsafe harness path {relative_path!r}; "
                "expected a YAML filename directly below harness/"
            )
        url = f"{AGENTS_RAW_BASE}/{version}/{relative_path}"
        if relative_path not in digest_cache:
            digest_cache[relative_path] = hashlib.sha256(
                fetch_bytes(url, timeout)
            ).hexdigest()
        new_pin = f"{url}#sha256={digest_cache[relative_path]}"
        old_pin = match.group("pin")
        if old_pin == new_pin:
            continue
        start, end = match.span("pin")
        updated_text = updated_text[:start] + new_pin + updated_text[end:]
        replacements.append(Replacement(path, old_pin, new_pin))

    if not replacements:
        return None
    return FilePlan(path, original, updated_text.encode("utf-8"), tuple(replacements))


def _standalone_pin_matches(
    path: Path, text: str
) -> tuple[re.Match[str] | None, re.Match[str] | None]:
    """Match the standalone image and policy pins in one harness file.

    Raise UpdateError when a top-level `image:` or `policy:` line exists but
    no pattern parses it, so a stale pin is never silently skipped.
    """
    image_match = STANDALONE_IMAGE_PATTERN.search(text)
    if image_match is None and TOP_LEVEL_IMAGE_PATTERN.search(text):
        raise UpdateError(
            f"{path}: could not parse top-level `image:` pin; "
            "expected `ghcr.io/fullsend-ai/fullsend-sandbox"
            "@sha256:<64 hex>`, optionally quoted"
        )
    policy_match = STANDALONE_POLICY_PATTERN.search(text)
    if policy_match is None and TOP_LEVEL_POLICY_PATTERN.search(text):
        raise UpdateError(
            f"{path}: could not parse top-level `policy:` pin; "
            "expected https://raw.githubusercontent.com/fullsend-ai/agents/"
            "vX.Y.Z/policies/base.yaml#sha256=<64 hex>, optionally quoted"
        )
    return image_match, policy_match


def _standalone_role(path: Path, text: str) -> str:
    """Return the top-level role, raising UpdateError when it is missing."""
    role_match = STANDALONE_ROLE_PATTERN.search(text)
    if role_match is None:
        raise UpdateError(
            f"{path}: missing or invalid top-level `role:`; "
            "expected a role such as `retro` to locate harness/<role>.yaml"
        )
    role = role_match.group("role")
    if role in {"", ".", ".."} or _SAFE_PATH_SEGMENT.fullmatch(role) is None:
        raise UpdateError(
            f"{path}: invalid top-level `role:`; role must be a single path segment"
        )
    return role


def _fetch_upstream_image(upstream_url: str, path: Path, timeout: float) -> str:
    """Fetch the upstream harness and return its top-level `image:` pin."""
    body = fetch_bytes(upstream_url, timeout)
    try:
        upstream_text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UpdateError(
            f"upstream harness {upstream_url} (referenced by {path}) is not valid UTF-8"
        ) from exc
    upstream_image = STANDALONE_IMAGE_PATTERN.search(upstream_text)
    if upstream_image is None:
        raise UpdateError(
            f"upstream harness {upstream_url} (referenced by {path}) "
            "has no top-level `image:` fullsend-sandbox pin"
        )
    return upstream_image.group("image")


def _standalone_image_edit(
    path: Path,
    version: str,
    image_match: re.Match[str],
    role: str,
    cache: dict[str, str],
    timeout: float,
) -> tuple[int, int, str, str] | None:
    """Plan the `image:` rewrite against the upstream harness at `version`."""
    upstream_url = f"{AGENTS_RAW_BASE}/{version}/harness/{role}.yaml"
    if upstream_url not in cache:
        cache[upstream_url] = _fetch_upstream_image(upstream_url, path, timeout)
    new_image = cache[upstream_url]
    old_image = image_match.group("image")
    if old_image == new_image:
        return None
    start, end = image_match.span("image")
    return (start, end, old_image, new_image)


def _standalone_policy_edit(
    version: str,
    policy_match: re.Match[str],
    cache: dict[str, str],
    timeout: float,
) -> tuple[int, int, str, str] | None:
    """Plan the `policy:` rewrite against the upstream policy at `version`."""
    policy_url = f"{AGENTS_RAW_BASE}/{version}/policies/base.yaml"
    if policy_url not in cache:
        cache[policy_url] = hashlib.sha256(fetch_bytes(policy_url, timeout)).hexdigest()
    new_url = f"{policy_url}#sha256={cache[policy_url]}"
    old_url = policy_match.group("url")
    if old_url == new_url:
        return None
    start, end = policy_match.span("url")
    return (start, end, old_url, new_url)


def _apply_pin_edits(
    path: Path,
    original: bytes,
    text: str,
    edits: list[tuple[int, int, str, str]],
) -> FilePlan:
    """Apply (start, end, old, new) edits right-to-left into a FilePlan."""
    updated_text = text
    replacements: list[Replacement] = []
    for start, end, old, new in sorted(edits, key=lambda edit: edit[0], reverse=True):
        updated_text = updated_text[:start] + new + updated_text[end:]
        replacements.append(Replacement(path, old, new))
    return FilePlan(path, original, updated_text.encode("utf-8"), tuple(replacements))


def _standalone_harness_plan(
    path: Path,
    original: bytes,
    text: str,
    version: str,
    cache: dict[str, str],
    timeout: float,
) -> FilePlan | None:
    """Plan the standalone image and policy edits against ``text``.

    ``text`` is usually the file's current content; ``main`` passes the
    ``update_harness_file`` output instead, so a standalone harness whose
    nested ``base:`` pin is refreshed in the same run gets one merged plan.
    """
    if TOP_LEVEL_BASE_PATTERN.search(text):
        # A top-level `base:` pin means `update_harness_file` owns this file.
        # HARNESS_PIN_PATTERN allows leading whitespace, so a nested `base:`
        # must not mark a standalone harness as base-owned.
        return None

    image_match, policy_match = _standalone_pin_matches(path, text)
    if image_match is None and policy_match is None:
        return None
    role = _standalone_role(path, text)

    edits: list[tuple[int, int, str, str]] = []
    if image_match is not None:
        edit = _standalone_image_edit(path, version, image_match, role, cache, timeout)
        if edit is not None:
            edits.append(edit)
    if policy_match is not None:
        edit = _standalone_policy_edit(version, policy_match, cache, timeout)
        if edit is not None:
            edits.append(edit)
    if not edits:
        return None

    return _apply_pin_edits(path, original, text, edits)


def update_standalone_harness_file(
    path: Path,
    version: str,
    cache: dict[str, str],
    timeout: float,
) -> FilePlan | None:
    """Plan the standalone image and policy edits for one harness file."""
    original, text = read_utf8(path)
    return _standalone_harness_plan(path, original, text, version, cache, timeout)


def _plan_harness_file(
    path: Path,
    version: str,
    digest_cache: dict[str, str],
    timeout: float,
) -> FilePlan | None:
    """Plan one file's harness and standalone edits as a single plan."""
    plan = update_harness_file(path, version, digest_cache, timeout)
    if plan is None:
        return update_standalone_harness_file(path, version, digest_cache, timeout)
    merged = _standalone_harness_plan(
        path,
        plan.original,
        plan.updated.decode("utf-8"),
        version,
        digest_cache,
        timeout,
    )
    if merged is None:
        return plan
    return FilePlan(
        path,
        plan.original,
        merged.updated,
        plan.replacements + merged.replacements,
    )


def update_branch_sync_wrapper(
    root: Path,
    version: str,
    digest_cache: dict[str, str],
    timeout: float,
) -> FilePlan | None:
    """Plan the `UPSTREAM_TAG` and `UPSTREAM_SHA256` edits for the wrapper.

    The wrapper at ``.fullsend/scripts/pre-fix-branch-sync.sh`` is optional:
    return None when it is absent. When present it must carry both pins, and
    the digest is that of upstream ``scripts/pre-fix.sh`` at ``version``
    (issue #725).
    """
    candidate = root / WRAPPER_PIN_PATH
    if not candidate.is_file():
        return None
    path = resolve_target(root, str(candidate))
    original, text = read_utf8(path)
    tag_match = WRAPPER_TAG_PATTERN.search(text)
    sha_match = WRAPPER_SHA256_PATTERN.search(text)
    if tag_match is None or sha_match is None:
        raise UpdateError(
            f'{path}: could not parse `UPSTREAM_TAG="<tag>"` and '
            '`UPSTREAM_SHA256="<64 lowercase hex>"` pins'
        )

    cache_key = "scripts/pre-fix.sh"
    if cache_key not in digest_cache:
        digest_cache[cache_key] = hashlib.sha256(
            fetch_bytes(f"{AGENTS_RAW_BASE}/{version}/{cache_key}", timeout)
        ).hexdigest()
    edits: list[tuple[int, int, str, str]] = []
    for match, group, new in (
        (tag_match, "tag", version),
        (sha_match, "sha", digest_cache[cache_key]),
    ):
        old = match.group(group)
        if old != new:
            start, end = match.span(group)
            edits.append((start, end, old, new))
    if not edits:
        return None
    return _apply_pin_edits(path, original, text, edits)


def update_workflow_file(
    path: Path,
    version: str,
    workflow_sha: str,
) -> FilePlan | None:
    original, text = read_utf8(path)
    matches = list(WORKFLOW_PIN_PATTERN.finditer(text))
    if not matches:
        return None

    updated_text = text
    replacements: list[Replacement] = []
    for match in reversed(matches):
        line_prefix = match.group("line_prefix")
        old_pin = match.group(0)[len(line_prefix) :]
        if (
            match.group("sha").lower() == workflow_sha.lower()
            and match.group("tag") == version
        ):
            continue
        separator = match.group("sep") or " # "
        quote = match.group("quote")
        new_pin = (
            f"{quote}{match.group('prefix')}{workflow_sha}{quote}{separator}{version}"
        )
        updated_text = (
            updated_text[: match.start()]
            + line_prefix
            + new_pin
            + updated_text[match.end() :]
        )
        replacements.append(Replacement(path, old_pin, new_pin))

    if not replacements:
        return None
    return FilePlan(path, original, updated_text.encode("utf-8"), tuple(replacements))


def _discover_known_shas(path: Path, text: str, root: Path | None = None) -> set[str]:
    """Discover known Fullsend workflow commit SHAs from doc blob URLs and repo workflows."""
    shas: set[str] = set()
    for match in DOC_BLOB_SHA_PATTERN.finditer(text):
        shas.add(match.group("sha").lower())
    try:
        current = path.parent.resolve()
        resolved_root = root.resolve() if root is not None else None
        depth = 0
        while True:
            if resolved_root is not None and not current.is_relative_to(resolved_root):
                break
            workflows_dir = current / ".github" / "workflows"
            if workflows_dir.is_dir():
                for wf in workflows_dir.glob("*.y*ml"):
                    try:
                        _, wf_text = read_utf8(wf)
                        for match in WORKFLOW_PIN_PATTERN.finditer(wf_text):
                            shas.add(match.group("sha").lower())
                    except (OSError, UpdateError) as exc:
                        print(
                            f"WARNING: unable to read workflow {wf} during known-SHA discovery: {exc}",
                            file=sys.stderr,
                        )
                break
            if resolved_root is not None:
                if current == resolved_root:
                    break
            else:
                depth += 1
                if depth >= 5:
                    break
            if current.parent == current:
                break
            current = current.parent
    except OSError as exc:
        print(
            f"WARNING: directory traversal error during known-SHA discovery from {path}: {exc}",
            file=sys.stderr,
        )
    return shas


def _has_fullsend_context(
    text: str,
    match_start: int,
    known_shas: set[str] | None = None,
) -> bool:
    """Return True if match_start is preceded by Fullsend context in the same paragraph.

    Disambiguates candidate pins in the contextual window by:
    - Requiring preceding Fullsend context with no intervening sentence boundaries.
    - If multiple candidate pins exist in the window, resolving by known Fullsend
      workflow commit lineage, closer context mentions, or explicit unrelated-tool markers.
    """
    prev_blank = -1
    for m in PARAGRAPH_BOUNDARY_PATTERN.finditer(text[:match_start]):
        prev_blank = m.end()
    window_start = 0 if prev_blank == -1 else prev_blank

    next_blank = PARAGRAPH_BOUNDARY_PATTERN.search(text[match_start:])
    window_end = len(text) if next_blank is None else match_start + next_blank.start()

    window_before_match = text[window_start:match_start]
    context_matches = list(DOC_INLINE_CONTEXT_PATTERN.finditer(window_before_match))
    if not context_matches:
        return False

    last_context = context_matches[-1]
    between = window_before_match[last_context.end() :]
    if bool(re.search(r"(?<!\be\.g)(?<!\bi\.e)(?:[.!?]\s|[.!?]$)", between)):
        return False

    window_text = text[window_start:window_end]
    pins_in_window = list(DOC_INLINE_SHA_PATTERN.finditer(window_text))
    if len(pins_in_window) <= 1:
        return True

    # Multiple candidate pins exist in the contextual window. Disambiguate.
    cand_offset = match_start - window_start
    cand_pin = next((p for p in pins_in_window if p.start() == cand_offset), None)
    cand_sha = cand_pin.group("sha").lower() if cand_pin else None

    # 1. Closer context check: if another Fullsend context mention appears after
    # this candidate and is closer to a subsequent candidate pin, this candidate
    # is not the target of the earlier context.
    for other_pin in pins_in_window:
        if other_pin.start() <= cand_offset:
            continue
        between_cand_and_other = window_text[cand_offset : other_pin.start()]
        other_contexts = list(
            DOC_INLINE_CONTEXT_PATTERN.finditer(between_cand_and_other)
        )
        if other_contexts:
            closer_context = other_contexts[-1]
            dist_to_other = other_pin.start() - (cand_offset + closer_context.end())
            dist_to_cand = cand_offset - last_context.end()
            between_other = window_text[
                cand_offset + closer_context.end() : other_pin.start()
            ]
            if (
                not bool(
                    re.search(
                        r"(?<!\be\.g)(?<!\bi\.e)(?:[.!?]\s|[.!?]$)", between_other
                    )
                )
                and dist_to_other <= dist_to_cand
            ):
                return False

    # 2. Known SHA lineage check: if known Fullsend SHAs are available,
    # prefer candidates matching known SHAs.
    if known_shas and cand_sha:
        other_shas = {p.group("sha").lower() for p in pins_in_window if p != cand_pin}
        cand_in_known = cand_sha in known_shas
        any_other_in_known = any(s in known_shas for s in other_shas)
        if cand_in_known and not any_other_in_known:
            return True
        if not cand_in_known and any_other_in_known:
            return False

    # 3. Content heuristics: inspect immediate preceding text for unrelated vs Fullsend markers.
    unrelated_pattern = re.compile(
        r"\b(unrelated(?:[- ]tool)?|other[- ]tool|third[- ]party|external[- ]tool)\b",
        re.IGNORECASE,
    )
    if cand_pin:
        cand_prefix = window_text[max(0, cand_pin.start() - 60) : cand_pin.start()]
        if unrelated_pattern.search(cand_prefix):
            return False

        other_prefixes = [
            window_text[max(0, p.start() - 60) : p.start()]
            for p in pins_in_window
            if p != cand_pin
        ]
        if all(unrelated_pattern.search(pref) for pref in other_prefixes):
            return True

    # 4. If multiple candidates remain ambiguous after all disambiguation steps,
    # skip to avoid silent corruption.
    return False


def update_doc_file(
    path: Path,
    version: str,
    workflow_sha: str,
    known_shas: Sequence[str] | set[str] | None = None,
    root: Path | None = None,
) -> FilePlan | None:
    """Resync Fullsend reusable-workflow commit/tag references in a doc.

    Matches two forms: ``fullsend-ai/fullsend`` workflow-file blob permalinks
    (under ``/.github/workflows/``), whose commit SHA segment is replaced in
    isolation, and inline code-span commit SHAs immediately followed by a
    parenthesized release tag (for example ``<sha> (vX.Y.Z)``) when preceded
    by a Fullsend reference in the same paragraph, whose SHA and tag are both
    replaced together. Permalinks to source code files (e.g. under ``/internal/``)
    are left untouched. A doc with no matching references is left untouched;
    docs are optional.
    """
    original, text = read_utf8(path)
    updated_text = text
    replacements: list[Replacement] = []

    for match in reversed(list(DOC_BLOB_SHA_PATTERN.finditer(updated_text))):
        if match.group("sha").lower() == workflow_sha.lower():
            continue
        old = match.group(0)
        new = f"{match.group('prefix')}{workflow_sha}{match.group('suffix')}"
        start, end = match.span()
        updated_text = updated_text[:start] + new + updated_text[end:]
        replacements.append(Replacement(path, old, new))

    discovered_shas = _discover_known_shas(path, text, root=root)
    effective_known_shas = (
        {s.lower() for s in known_shas} | discovered_shas
        if known_shas is not None
        else discovered_shas
    )

    inline_matches = list(DOC_INLINE_SHA_PATTERN.finditer(updated_text))
    valid_matches: list[re.Match[str]] = []
    for match in inline_matches:
        if _has_fullsend_context(
            updated_text, match.start(), known_shas=effective_known_shas
        ):
            valid_matches.append(match)

    for match in reversed(valid_matches):
        if (
            match.group("sha").lower() == workflow_sha.lower()
            and match.group("tag") == version
        ):
            continue
        old = match.group(0)
        new = f"`{workflow_sha}`{match.group('between')}{version}{match.group('after')}"
        start, end = match.span()
        updated_text = updated_text[:start] + new + updated_text[end:]
        replacements.append(Replacement(path, old, new))

    if not replacements:
        return None
    return FilePlan(path, original, updated_text.encode("utf-8"), tuple(replacements))


def atomic_write(path: Path, content: bytes) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=str(path.parent)
    )
    try:
        with os.fdopen(file_descriptor, "wb") as temporary_file:
            temporary_file.write(content)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.chmod(temporary_name, mode)
        os.replace(temporary_name, path)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def relative_path(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def refresh_lock(root: Path, fullsend_bin: str, timeout: float) -> str | None:
    """Refresh .fullsend/lock.yaml via `fullsend lock --all --update`.

    Returns the command's stdout, or None when there is no .fullsend
    directory (nothing to lock). Raises UpdateError when fullsend is not
    installed, times out, or exits non-zero, so a human upgrading sees why
    a pinned base pre_script/post_script pin (issue #646) was not refreshed
    instead of silently leaving it stale.
    """
    fullsend_dir = root / ".fullsend"
    if not fullsend_dir.is_dir():
        return None

    command = [
        fullsend_bin,
        "lock",
        "--all",
        "--update",
        "--fullsend-dir",
        str(fullsend_dir),
    ]
    try:
        result = subprocess.run(
            command,
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise UpdateError(
            f"{fullsend_bin} is required to refresh .fullsend/lock.yaml "
            "(pass --skip-lock-refresh to update pins without it)"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError(
            f"timed out after {timeout:g}s refreshing .fullsend/lock.yaml "
            "(pass --lock-timeout to raise the limit)"
        ) from exc
    except OSError as exc:
        raise UpdateError(
            f"cannot run {fullsend_bin} to refresh .fullsend/lock.yaml: {exc}"
        ) from exc

    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "unknown error"
        raise UpdateError(f"refreshing .fullsend/lock.yaml failed: {detail}")
    return result.stdout


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Update Fullsend harness hashes, branch-sync wrapper pins, standalone harness image and policy pins, reusable workflow commit pins, and doc commit references."
    )
    parser.add_argument(
        "--version",
        required=True,
        help="Fullsend release version, for example v0.44.0",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="repository root (default: current directory)",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="write the resolved pins; otherwise print a dry-run plan",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail if any pin is stale without modifying files",
    )
    parser.add_argument(
        "--harness-file",
        action="append",
        metavar="PATH",
        help="explicit harness file; may be repeated",
    )
    parser.add_argument(
        "--workflow-file",
        action="append",
        metavar="PATH",
        help="explicit workflow file; may be repeated",
    )
    parser.add_argument(
        "--doc-file",
        action="append",
        metavar="PATH",
        help=(
            "explicit Markdown doc file to resync Fullsend commit/tag "
            "references in; may be repeated. Defaults to every *.md file "
            "under docs/, when present"
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="network and git timeout in seconds (default: 30)",
    )
    parser.add_argument(
        "--lock-timeout",
        type=float,
        default=300.0,
        help="timeout for 'fullsend lock --all --update' in seconds (default: 300)",
    )
    parser.add_argument(
        "--skip-lock-refresh",
        action="store_true",
        help="do not run 'fullsend lock --all --update' after writing pins",
    )
    parser.add_argument(
        "--fullsend-bin",
        default="fullsend",
        help="fullsend executable used to refresh .fullsend/lock.yaml (default: fullsend)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.write and args.check:
        parser.error("--write and --check cannot be used together")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.lock_timeout <= 0:
        parser.error("--lock-timeout must be positive")

    root = args.root.resolve()
    if not root.is_dir():
        parser.error(f"repository root is not a directory: {root}")

    try:
        version = normalize_version(args.version)
        harness_files = discover_targets(root, args.harness_file, "harness")
        workflow_files = discover_targets(root, args.workflow_file, "workflow")
        digest_cache: dict[str, str] = {}
        plans: list[FilePlan] = []
        harness_match_count = 0
        workflow_match_count = 0

        for path in harness_files:
            _, text = read_utf8(path)
            harness_match_count += len(list(HARNESS_PIN_PATTERN.finditer(text)))
            harness_match_count += len(STANDALONE_IMAGE_PATTERN.findall(text))
            harness_match_count += len(STANDALONE_POLICY_PATTERN.findall(text))
            plan = _plan_harness_file(path, version, digest_cache, args.timeout)
            if plan is not None:
                plans.append(plan)

        wrapper_plan = update_branch_sync_wrapper(
            root, version, digest_cache, args.timeout
        )
        if wrapper_plan is not None:
            plans.append(wrapper_plan)

        known_workflow_shas: set[str] = set()
        for path in workflow_files:
            _, text = read_utf8(path)
            matches = list(WORKFLOW_PIN_PATTERN.finditer(text))
            workflow_match_count += len(matches)
            for match in matches:
                known_workflow_shas.add(match.group("sha").lower())

        if harness_match_count == 0:
            raise UpdateError(
                "no Fullsend agents harness pins found; pass --harness-file for a non-standard layout"
            )
        if workflow_match_count == 0:
            raise UpdateError(
                "no Fullsend reusable workflow pins found; pass --workflow-file for a non-standard layout"
            )

        workflow_sha = resolve_workflow_sha(version, args.timeout)
        for path in workflow_files:
            plan = update_workflow_file(path, version, workflow_sha)
            if plan is not None:
                plans.append(plan)

        doc_files = discover_targets(root, args.doc_file, "doc")
        for path in doc_files:
            plan = update_doc_file(
                path,
                version,
                workflow_sha,
                known_shas=known_workflow_shas,
                root=root,
            )
            if plan is not None:
                plans.append(plan)
    except (OSError, UpdateError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    print(f"Fullsend target: {version}")
    print(f"Reusable workflow commit: {workflow_sha}")
    if plans:
        for plan in plans:
            for replacement in plan.replacements:
                print(
                    f"{relative_path(plan.path, root)}: "
                    f"{replacement.old} -> {replacement.new}"
                )
    else:
        print("All discovered Fullsend pins already match the target release.")
        if not args.write:
            return 0

    if args.check:
        print("Fullsend pins are stale.", file=sys.stderr)
        return 1
    if not args.write:
        print("Dry run only; rerun with --write to apply these updates.")
        return 0

    if plans:
        for plan in plans:
            try:
                if plan.path.read_bytes() != plan.original:
                    print(
                        f"ERROR: {relative_path(plan.path, root)} changed since planning; "
                        "re-run the updater to plan again",
                        file=sys.stderr,
                    )
                    return 2
                atomic_write(plan.path, plan.updated)
            except OSError as exc:
                print(
                    f"ERROR: failed to write {relative_path(plan.path, root)}: {exc}",
                    file=sys.stderr,
                )
                return 2
        print(f"Updated {len(plans)} file(s).")

    if not args.skip_lock_refresh:
        try:
            lock_stdout = refresh_lock(root, args.fullsend_bin, args.lock_timeout)
        except UpdateError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if lock_stdout is not None:
            print("Refreshed .fullsend/lock.yaml.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
