"""Tests for the coordinator preflight's evidence artifact verifier (#367)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

if __package__:
    from scripts import verify_evidence_artifact as checker
else:
    import verify_evidence_artifact as checker

COMMIT_SHA = "a" * 40


def _zip_bytes(name: str, content: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, content)
    return buffer.getvalue()


def _report(
    status: str = "complete", commit_sha: str = COMMIT_SHA, schema_version: int = 1
) -> dict:
    return {
        "schema_version": schema_version,
        "commit_sha": commit_sha,
        "status": status,
        "collection": {"status": status, "exit_code": 0},
        "summary": {
            "active_requirements": 1,
            "passing": 1,
            "failing": 0,
            "skipped": 0,
            "untested": 0,
            "incomplete": 0,
        },
        "requirements": [],
    }


class VerifyAndExtractTests(unittest.TestCase):
    def test_valid_single_file_archive_round_trips(self) -> None:
        """A single-file zip whose digest matches is extracted as JSON."""
        report = _report()
        content = json.dumps(report).encode("utf-8")
        raw_zip = _zip_bytes("evidence-report.json", content)
        digest = f"sha256:{hashlib.sha256(raw_zip).hexdigest()}"
        extracted = checker.verify_and_extract(raw_zip, digest)
        self.assertEqual(extracted, report)

    def test_digest_mismatch_raises(self) -> None:
        """A digest that does not match the archive content raises."""
        content = json.dumps(_report()).encode("utf-8")
        raw_zip = _zip_bytes("evidence-report.json", content)
        wrong_digest = "sha256:" + "0" * 64
        with self.assertRaises(checker.EvidenceArtifactError) as context:
            checker.verify_and_extract(raw_zip, wrong_digest)
        self.assertIn("mismatch", str(context.exception))

    def test_malformed_digest_prefix_raises(self) -> None:
        """A digest not using the sha256: prefix raises before any hashing."""
        content = json.dumps(_report()).encode("utf-8")
        raw_zip = _zip_bytes("evidence-report.json", content)
        with self.assertRaises(checker.EvidenceArtifactError):
            checker.verify_and_extract(raw_zip, "md5:" + "0" * 32)

    def test_not_a_zip_raises(self) -> None:
        """Non-zip bytes raise instead of a traceback leaking out."""
        raw_bytes = b"not a zip file"
        digest = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
        with self.assertRaises(checker.EvidenceArtifactError):
            checker.verify_and_extract(raw_bytes, digest)

    def test_multiple_files_in_archive_raises(self) -> None:
        """An archive with more than one file is rejected (unexpected shape)."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a.json", b"{}")
            archive.writestr("b.json", b"{}")
        raw_zip = buffer.getvalue()
        digest = f"sha256:{hashlib.sha256(raw_zip).hexdigest()}"
        with self.assertRaises(checker.EvidenceArtifactError) as context:
            checker.verify_and_extract(raw_zip, digest)
        self.assertIn("exactly one file", str(context.exception))

    def test_non_json_content_raises(self) -> None:
        """Valid zip, valid digest, but non-JSON content still raises."""
        content = b"not json"
        raw_zip = _zip_bytes("evidence-report.json", content)
        digest = f"sha256:{hashlib.sha256(raw_zip).hexdigest()}"
        with self.assertRaises(checker.EvidenceArtifactError):
            checker.verify_and_extract(raw_zip, digest)

    def test_json_array_is_rejected(self) -> None:
        """A JSON array (not an object) is rejected."""
        content = b"[1, 2, 3]"
        raw_zip = _zip_bytes("evidence-report.json", content)
        digest = f"sha256:{hashlib.sha256(raw_zip).hexdigest()}"
        with self.assertRaises(checker.EvidenceArtifactError):
            checker.verify_and_extract(raw_zip, digest)


class ReportIsCompleteTests(unittest.TestCase):
    def test_complete_matching_report_passes(self) -> None:
        """A complete report for the expected commit passes."""
        complete, reason = checker.report_is_complete(_report(), COMMIT_SHA)
        self.assertTrue(complete)
        self.assertEqual(reason, "")

    def test_incomplete_status_fails(self) -> None:
        """A report whose status is not 'complete' fails."""
        complete, reason = checker.report_is_complete(
            _report(status="incomplete"), COMMIT_SHA
        )
        self.assertFalse(complete)
        self.assertIn("incomplete", reason)

    def test_wrong_commit_fails(self) -> None:
        """A report for a different commit than expected fails."""
        complete, reason = checker.report_is_complete(
            _report(commit_sha="b" * 40), COMMIT_SHA
        )
        self.assertFalse(complete)
        self.assertIn("commit_sha", reason)

    def test_unsupported_schema_version_fails(self) -> None:
        """A report with an unrecognized schema_version fails closed."""
        complete, reason = checker.report_is_complete(
            _report(schema_version=2), COMMIT_SHA
        )
        self.assertFalse(complete)
        self.assertIn("schema_version", reason)


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        """Create an isolated working directory for artifact and output files."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.zip_path = self.root / "artifact.zip"
        self.out_path = self.root / "report.json"

    def _run(
        self, content: bytes, digest: str | None = None, commit_sha: str = COMMIT_SHA
    ) -> tuple[int, str]:
        raw_zip = _zip_bytes("evidence-report.json", content)
        self.zip_path.write_bytes(raw_zip)
        if digest is None:
            digest = f"sha256:{hashlib.sha256(raw_zip).hexdigest()}"
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = checker.main(
                [
                    str(self.zip_path),
                    "--expected-digest",
                    digest,
                    "--expected-commit-sha",
                    commit_sha,
                    "--out",
                    str(self.out_path),
                ]
            )
        return status, out.getvalue()

    def test_complete_report_exits_zero_and_writes_output(self) -> None:
        """A verified, complete report exits 0 and writes the report file."""
        content = json.dumps(_report()).encode("utf-8")
        status, output = self._run(content)
        self.assertEqual(status, 0)
        self.assertIn("COMPLETE", output)
        self.assertEqual(
            json.loads(self.out_path.read_text(encoding="utf-8")), _report()
        )

    def test_incomplete_report_exits_two_but_still_writes_output(self) -> None:
        """A verified but incomplete report exits 2 and still writes the file.

        The caller (the coordinator preflight) defers rather than fails
        closed on this path, since incomplete evidence can be a transient
        gap; the extracted report is still written for diagnostics.
        """
        report = _report(status="incomplete")
        content = json.dumps(report).encode("utf-8")
        status, output = self._run(content)
        self.assertEqual(status, 2)
        self.assertIn("INCOMPLETE", output)
        self.assertTrue(self.out_path.exists())

    def test_digest_mismatch_exits_one_and_writes_nothing(self) -> None:
        """An integrity failure exits 1 and never writes the output file."""
        content = json.dumps(_report()).encode("utf-8")
        wrong_digest = "sha256:" + "0" * 64
        status, _output = self._run(content, digest=wrong_digest)
        self.assertEqual(status, 1)
        self.assertFalse(self.out_path.exists())


if __name__ == "__main__":
    unittest.main()
