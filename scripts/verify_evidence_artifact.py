#!/usr/bin/env python3
"""Verify and extract the main evidence report artifact for the coordinator.

The trusted preflight for the repository-owned coordinator (issue #367,
docs/architecture.md "Appendix C: Coordinator execution contract" and
"Repository-owned coordinator and Fullsend integration") downloads the main
evidence report artifact (``scripts/generate_evidence_report.py``) by
artifact ID from the latest completed main evidence run, then must check the
report's SHA and completeness before staging it for the coordinator agent.
Downloading and listing GitHub Actions runs needs the GitHub API and is done
from the calling shell script (``gh api``); this module does the
network-free, deterministic part so it can be unit tested without a GitHub
API double: unwrap the single-file ZIP GitHub always wraps an artifact in,
verify its SHA-256 digest against the one reported by the Artifacts API
(``GET /repos/{owner}/{repo}/actions/artifacts/{artifact_id}`` -> ``digest``,
formatted ``sha256:<hex>``), parse the report JSON, and judge completeness.

A missing, truncated, or digest-mismatched artifact and an incomplete or
wrong-commit report are both "unknown evidence" that cannot support
coordinator admission or closure judgments (docs/architecture.md, "Evidence
report"); the caller treats both as a reason to defer the run, not to trust
partial data.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

EXPECTED_SCHEMA_VERSION = 1
COMPLETE_STATUS = "complete"
_DIGEST_PREFIX = "sha256:"
_HEX_DIGITS = frozenset("0123456789abcdef")


class EvidenceArtifactError(ValueError):
    """The downloaded evidence artifact failed an integrity or shape check."""


def _parse_expected_digest(expected_digest: str) -> str:
    """Return the lowercase hex digest from a ``sha256:<hex>`` value."""
    if not expected_digest.startswith(_DIGEST_PREFIX):
        raise EvidenceArtifactError(
            f"unsupported artifact digest algorithm: {expected_digest!r}"
        )
    expected_hex = expected_digest[len(_DIGEST_PREFIX) :].lower()
    if len(expected_hex) != 64 or any(c not in _HEX_DIGITS for c in expected_hex):
        raise EvidenceArtifactError(f"malformed artifact digest: {expected_digest!r}")
    return expected_hex


def verify_and_extract(zip_bytes: bytes, expected_digest: str) -> dict[str, Any]:
    """Extract the single JSON report from *zip_bytes* and verify its digest.

    *expected_digest* is the GitHub Actions Artifacts API ``digest`` field
    for the downloaded artifact, formatted ``sha256:<hex>``. Raises
    ``EvidenceArtifactError`` when the archive is malformed, holds anything
    other than exactly one file, the extracted content's digest does not
    match, or the content is not a JSON object.
    """
    expected_hex = _parse_expected_digest(expected_digest)

    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile as exc:
        raise EvidenceArtifactError(
            f"evidence artifact is not a valid zip file: {exc}"
        ) from exc

    with archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        if len(names) != 1:
            raise EvidenceArtifactError(
                "expected exactly one file in the evidence artifact, found "
                f"{len(names)}: {names}"
            )
        content = archive.read(names[0])

    actual_hex = hashlib.sha256(content).hexdigest()
    if actual_hex != expected_hex:
        raise EvidenceArtifactError(
            f"evidence artifact digest mismatch: expected {expected_hex}, "
            f"got {actual_hex}"
        )

    try:
        report = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceArtifactError(
            f"evidence report is not valid JSON: {exc}"
        ) from exc
    if not isinstance(report, dict):
        raise EvidenceArtifactError("evidence report is not a JSON object")
    return report


def report_is_complete(
    report: dict[str, Any], expected_commit_sha: str
) -> tuple[bool, str]:
    """Return ``(True, "")`` when *report* is usable evidence for a commit.

    Returns ``(False, reason)`` when the report's schema is not the one this
    preflight understands, its collection ``status`` is not ``"complete"``,
    or its ``commit_sha`` does not match *expected_commit_sha* (the verified
    main commit; see ``scripts/generate_evidence_report.py`` for the report
    shape). Any of these makes the evidence unusable for admission or
    closure judgments, the same as a missing report (docs/architecture.md,
    "Evidence report").
    """
    schema_version = report.get("schema_version")
    if schema_version != EXPECTED_SCHEMA_VERSION:
        return False, f"unsupported evidence report schema_version: {schema_version!r}"

    status = report.get("status")
    if status != COMPLETE_STATUS:
        return False, f"evidence report collection status is {status!r}, not 'complete'"

    commit_sha = report.get("commit_sha")
    if commit_sha != expected_commit_sha:
        return False, (
            f"evidence report commit_sha {commit_sha!r} does not match the "
            f"verified main commit {expected_commit_sha!r}"
        )

    return True, ""


def main(argv: list[str] | None = None) -> int:
    """Verify, extract, and judge the completeness of an evidence artifact.

    Exit codes: ``0`` the report verified and is complete for the expected
    commit; ``1`` the artifact failed an integrity check (bad zip, wrong
    file count, digest mismatch, invalid JSON) -- a hard failure; ``2`` the
    artifact verified but the report is incomplete or for the wrong commit
    -- the caller should defer rather than fail closed, since this can be a
    transient CI timing gap.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "zip_path", type=Path, help="Path to the downloaded artifact zip"
    )
    parser.add_argument(
        "--expected-digest", required=True, help="sha256:<hex> from the Artifacts API"
    )
    parser.add_argument(
        "--expected-commit-sha", required=True, help="Verified main commit SHA"
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Where to write the verified report JSON",
    )
    args = parser.parse_args(argv)

    try:
        zip_bytes = args.zip_path.read_bytes()
    except OSError as exc:
        print(f"::error::could not read evidence artifact: {exc}", file=sys.stderr)
        return 1

    try:
        report = verify_and_extract(zip_bytes, args.expected_digest)
    except EvidenceArtifactError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    complete, reason = report_is_complete(report, args.expected_commit_sha)
    if not complete:
        print(f"INCOMPLETE:{reason}")
        return 2

    print("COMPLETE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
