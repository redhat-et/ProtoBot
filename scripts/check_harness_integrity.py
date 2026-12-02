#!/usr/bin/env python3
"""Validate pinned Fullsend harness URLs and optionally verify their hashes.

By default this checks local ``.fullsend/harness/*.yaml`` and
``.fullsend/harness/*.yml`` entries without network access. Pass ``--online``
to fetch each pinned raw file and compare its exact response bytes with the
recorded SHA-256 digest, or ``--online-if-ci`` to do so only when ``CI=true``.

When a harness overlay does not set its own ``pre_script``/``post_script``,
the inherited base script applies, but the harness's ``#sha256=`` fragment
covers only the composed YAML, not that separate script file (issue #646).
This module also requires a fresh ``.fullsend/lock.yaml`` entry pinning each
such inherited script, mirroring the pin fullsend's own ``checkLockedHash``
enforces at run time.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import sys
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

try:
    import yaml
except ImportError:  # pragma: no cover - PyYAML is a declared hook dependency
    yaml = None

REPO_ROOT = Path(__file__).resolve().parent.parent
HARNESS_DIRECTORY = Path(".fullsend") / "harness"
LOCK_FILE_PATH = Path(".fullsend") / "lock.yaml"
# Base script fields a harness overlay can inherit from its pinned base
# instead of setting locally. Mirrors the field names fullsend's own
# resolveBaseScripts records in lock.yaml (internal/harness/compose.go).
INHERITABLE_SCRIPT_FIELDS = ("pre_script", "post_script")
NETWORK_TIMEOUT_SECONDS = 10
NETWORK_READ_DEADLINE_SECONDS = 30
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
RESPONSE_READ_CHUNK_BYTES = 64 * 1024

_BASE_KEY_CANDIDATE = re.compile(r"^(?P<key>base|\"base\"|'base')(?=[: \t]|$)")
_BASE_ENTRY = re.compile(r"base:[ \t]*(?P<value>.*)")
_PINNED_BASE_URL = re.compile(
    r"(?P<base_dir>https://raw\.githubusercontent\.com/fullsend-ai/agents/"
    r"(?P<version>v[0-9]+\.[0-9]+\.[0-9]+"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)/)"
    r"(?P<path>[^?#]+)#sha256=(?P<sha256>[0-9a-f]{64})"
)
_PINNED_DEP_URL = re.compile(
    r"https://raw\.githubusercontent\.com/fullsend-ai/agents/"
    r"v[0-9]+\.[0-9]+\.[0-9]+"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?/"
    r"(?P<path>[^?#]+)"
)
_SAFE_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")
_TOP_LEVEL_KEY_CANDIDATE = re.compile(
    r"^(?P<key>[A-Za-z_][A-Za-z0-9_]*)[ \t]*:(?=[ \t]|$)"
)
_LOCK_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class HarnessIntegrityError(ValueError):
    """A harness file does not have one safe, pinned base URL."""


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
    base_dir: str = ""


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
        base_dir=match.group("base_dir"),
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
    if "\\" in value[:end]:
        raise HarnessIntegrityError("base URL must use literal characters")
    _check_quoted_suffix(value[end:])
    return decoded


def load_pinned_base(path: Path) -> PinnedBase:
    """Read one explicit top-level ``base`` scalar from a harness YAML file."""
    # shortcut: only simple one-line top-level scalars are parsed, upgrade if
    # the harness format permits flow-style or complex base nodes.
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise HarnessIntegrityError(
            f"cannot read harness YAML ({type(error).__name__})"
        ) from None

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


def _display_path(path: Path) -> str:
    try:
        return path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _top_level_keys(content: str) -> set[str]:
    """Return the set of column-0 YAML mapping keys in content."""
    keys: set[str] = set()
    for line in content.splitlines():
        match = _TOP_LEVEL_KEY_CANDIDATE.match(line)
        if match is not None:
            keys.add(match.group("key"))
    return keys


def inherited_script_fields(path: Path) -> list[str]:
    """Return base script fields this harness overlay does not set itself.

    A harness overlay that declares its own ``pre_script``/``post_script``
    replaces the base value instead of chaining to it (see
    ``.fullsend/README.md``), so only fields absent here fall through to the
    pinned base and need a lock entry.
    """
    try:
        content = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return []
    local_keys = _top_level_keys(content)
    return [field for field in INHERITABLE_SCRIPT_FIELDS if field not in local_keys]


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
    return data


def _is_safe_locked_dep_url(url: object) -> bool:
    """Return whether url is a well-formed agents repository raw HTTPS URL."""
    if not isinstance(url, str):
        return False
    match = _PINNED_DEP_URL.fullmatch(url)
    if match is None:
        return False
    path = match.group("path")
    segments = path.split("/")
    return not any(
        segment in {"", ".", ".."} or _SAFE_PATH_SEGMENT.fullmatch(segment) is None
        for segment in segments
    )


def check_harness_lock_coverage(path: Path, lock_data: dict | None) -> list[str]:
    """Require a fresh lock entry pinning each inherited base script.

    fullsend's own ``checkLockedHash`` (internal/harness/compose.go) already
    enforces a locked pre_script/post_script hash at run time once
    .fullsend/lock.yaml pins it; this is the repo-hygiene check ensuring
    that pin exists and stays current with the harness overlay.
    """
    display_path = _display_path(path)
    inherited = inherited_script_fields(path)
    if not inherited:
        return []

    harness_name = path.stem
    lock_display = LOCK_FILE_PATH.as_posix()
    fields = ", ".join(inherited)

    if lock_data is None:
        diagnostic = (
            f"{display_path}: inherits base {fields} with no {lock_display}; "
            f"run 'fullsend lock {harness_name}' to pin it"
        )
        return [diagnostic]

    harnesses = lock_data.get("harnesses")
    entry = harnesses.get(harness_name) if isinstance(harnesses, dict) else None
    if not isinstance(entry, dict):
        diagnostic = (
            f"{display_path}: {lock_display} has no entry for harness "
            f"{harness_name!r}; run 'fullsend lock {harness_name}' to add one"
        )
        return [diagnostic]

    try:
        current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as error:
        return [f"{display_path}: cannot read harness file ({type(error).__name__})"]

    if entry.get("sha256") != current_hash:
        diagnostic = (
            f"{display_path}: {lock_display} entry for {harness_name!r} is stale; "
            f"run 'fullsend lock --update {harness_name}' to refresh it"
        )
        return [diagnostic]

    dependencies = entry.get("dependencies")
    dep_list = dependencies if isinstance(dependencies, list) else []
    locked_by_field = {
        dep.get("field"): dep for dep in dep_list if isinstance(dep, dict)
    }

    try:
        pinned_base = load_pinned_base(path)
    except HarnessIntegrityError:
        pinned_base = None
    base_dir = pinned_base.base_dir if pinned_base is not None else None

    diagnostics: list[str] = []
    for field in inherited:
        dep = locked_by_field.get(field)
        if dep is None:
            diagnostics.append(
                f"{display_path}: {lock_display} entry for {harness_name!r} does "
                f"not pin inherited {field}; run "
                f"'fullsend lock --update {harness_name}' to pin it"
            )
            continue

        dep_sha256 = dep.get("sha256")
        if not isinstance(dep_sha256, str) or not _LOCK_SHA256.fullmatch(dep_sha256):
            diagnostics.append(
                f"{display_path}: {lock_display} entry for {harness_name!r} field "
                f"{field!r} has an invalid sha256"
            )

        dep_url = dep.get("url")
        if not _is_safe_locked_dep_url(dep_url):
            diagnostics.append(
                f"{display_path}: {lock_display} entry for {harness_name!r} field "
                f"{field!r} has no pinned HTTPS URL"
            )
        elif base_dir is not None and not str(dep_url).startswith(base_dir):
            diagnostics.append(
                f"{display_path}: {lock_display} field {field!r} is pinned to a "
                f"URL outside the base version {display_path} pins; run "
                f"'fullsend lock --update {harness_name}' to re-pin it"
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
            f"SHA-256 mismatch for pinned URL (expected {expected_sha256}, "
            f"got {actual_sha256})"
        )
        return [diagnostic]
    return []


def check_harness_lock_online(path: Path, lock_data: dict | None) -> list[str]:
    """Verify each inherited, locked script's exact bytes against its pin.

    Only called once ``check_harness_lock_coverage`` finds no structural
    diagnostics, so the lock entry and dependency shape are already known
    good.
    """
    if lock_data is None:
        return []
    try:
        load_pinned_base(path)
    except HarnessIntegrityError:
        return []
    inherited = inherited_script_fields(path)
    if not inherited:
        return []

    harnesses = lock_data.get("harnesses")
    entry = harnesses.get(path.stem) if isinstance(harnesses, dict) else None
    if not isinstance(entry, dict):
        return []
    dependencies = entry.get("dependencies")
    dep_list = dependencies if isinstance(dependencies, list) else []
    locked_by_field = {
        dep.get("field"): dep for dep in dep_list if isinstance(dep, dict)
    }

    display_path = _display_path(path)
    diagnostics: list[str] = []
    for field in inherited:
        dep = locked_by_field.get(field)
        if not isinstance(dep, dict):
            continue
        url, expected_sha256 = dep.get("url"), dep.get("sha256")
        if not isinstance(url, str) or not isinstance(expected_sha256, str):
            continue
        if not _is_safe_locked_dep_url(url):
            continue
        for diagnostic in _fetch_and_verify_sha256(url, expected_sha256):
            diagnostics.append(f"{display_path}: {field}: {diagnostic}")
    return diagnostics


def check_harness_file(path: Path, online: bool = False) -> list[str]:
    """Return file-specific diagnostics for one harness file."""
    display_path = _display_path(path)
    try:
        pinned_base = load_pinned_base(path)
    except HarnessIntegrityError as error:
        return [f"{display_path}: {error}"]

    if not online:
        return []

    try:
        opener = urllib.request.build_opener(_NoRedirectHandler())
        with opener.open(
            pinned_base.fetch_url,
            timeout=NETWORK_TIMEOUT_SECONDS,
        ) as response:
            response_url = _response_url(response)
            if response_url != pinned_base.fetch_url:
                raise _UnexpectedRedirectError(
                    "final response URL is missing or differs from pinned base URL"
                )
            content = _read_response_content(response)
    except _UnexpectedRedirectError as error:
        return [f"{display_path}: {error}"]
    except _ResponseTooLargeError as error:
        return [f"{display_path}: {error}"]
    except _ResponseReadDeadlineError as error:
        return [f"{display_path}: {error}"]
    except TimeoutError:
        return [f"{display_path}: timed out while fetching pinned base URL"]
    except (OSError, http.client.HTTPException):
        return [f"{display_path}: failed to fetch pinned base URL"]

    actual_sha256 = hashlib.sha256(content).hexdigest()
    if actual_sha256 != pinned_base.expected_sha256:
        diagnostic = (
            f"{display_path}: SHA-256 mismatch for pinned base URL "
            f"(expected {pinned_base.expected_sha256}, got {actual_sha256})"
        )
        return [diagnostic]
    return []


def discover_harness_files(repo_root: Path = REPO_ROOT) -> list[Path]:
    """Return YAML harness files directly inside the configured directory."""
    directory = repo_root / HARNESS_DIRECTORY
    return sorted((*directory.glob("*.yaml"), *directory.glob("*.yml")))


def check_harness_files(
    files: Iterable[Path],
    online: bool = False,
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
        harness_diagnostics = check_harness_file(path, online=online)
        diagnostics.extend(harness_diagnostics)
        lock_diagnostics = check_harness_lock_coverage(path, lock_data)
        diagnostics.extend(lock_diagnostics)
        if online and not harness_diagnostics and not lock_diagnostics:
            diagnostics.extend(check_harness_lock_online(path, lock_data))
    return diagnostics


def _ci_is_enabled() -> bool:
    """Return whether the environment explicitly enables online CI checks.

    ``ci_is_enabled`` is imported here, not at module import time, like
    ``scripts/lint.py``'s ``_load_config``'s PyYAML import: the
    gate-invariant checker only resolves module-scope imports for a
    reached dependency, and a bare ``import ci`` does not resolve when
    this module is reached as ``scripts.check_harness_integrity``
    rather than run directly (ADR-0005).
    """
    try:
        from ci import ci_is_enabled
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.ci import ci_is_enabled
    return ci_is_enabled()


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

    lock_data: dict | None = None
    lock_error: str | None = None
    try:
        lock_data = load_lock_file(REPO_ROOT)
    except LockFileError as error:
        lock_error = str(error)

    diagnostics = check_harness_files(
        files, online=online, lock_data=lock_data, lock_error=lock_error
    )
    if diagnostics:
        for diagnostic in diagnostics:
            print(f"ERROR: {diagnostic}", file=sys.stderr)
        return 1

    validation_mode = "online integrity" if online else "offline structure"
    print(f"Validated {len(files)} harness file(s) ({validation_mode}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
