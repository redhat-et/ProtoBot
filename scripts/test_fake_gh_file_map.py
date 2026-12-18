"""Unit tests for scripts/fake_gh_file_map.py (issue #1226).

Exercises the per-endpoint file-map mode directly -- independent of any
consuming test suite -- so the dispatch table contract, the
JSON-array/verbatim serving rule, ``empty_fails`` gating, ``extra_cases``
splicing, and ``key=@file`` logging are verified in isolation.
``scripts/test_pre_protobot_coordinator.py`` exercises the same mode
indirectly, through the production pre-script it covers.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import fake_gh_file_map, host_tool
else:
    import fake_gh_file_map
    import host_tool

COVERS = ("scripts/fake_gh_file_map.py",)

HOST_TOOLS = ("bash", "cat", "python3", "jq")


class FakeGhFileMapTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)

        self.fixtures = tmp / "fixtures"
        self.fixtures.mkdir()
        self.bin_dir = tmp / "bin"
        self.bin_dir.mkdir()
        for tool in HOST_TOOLS:
            (self.bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))

        self.log = tmp / "gh.log"
        self.log.write_text("", encoding="utf-8")

        self.base_env = {
            "PATH": str(self.bin_dir),
            "HOME": str(tmp),
            "FAKE_GH_LOG": str(self.log),
        }

    def _write(self, name: str, content: str) -> Path:
        path = self.fixtures / name
        path.write_text(content, encoding="utf-8")
        return path

    def _write_json(self, name: str, obj: object) -> Path:
        return self._write(name, json.dumps(obj))

    def _write_fake(
        self,
        table: tuple[fake_gh_file_map.FileMapEntry, ...],
        *,
        extra_cases: str = "",
    ) -> Path:
        return fake_gh_file_map.write(self.bin_dir, table, extra_cases=extra_cases)

    def _run(
        self, gh: Path, *args: str, **extra: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(gh), *args],
            env={**self.base_env, **extra},
            capture_output=True,
            text=True,
            check=False,
        )

    def _log(self) -> str:
        return self.log.read_text(encoding="utf-8")


class WriteTests(FakeGhFileMapTestCase):
    def test_write_creates_executable_file(self) -> None:
        gh = self._write_fake(())
        self.assertTrue(gh.is_file())
        self.assertEqual(gh.name, "gh")
        self.assertTrue(gh.stat().st_mode & 0o111)

    def test_write_honors_custom_name(self) -> None:
        gh = fake_gh_file_map.write(self.bin_dir, (), name="gh-other")
        self.assertEqual(gh.name, "gh-other")
        self.assertTrue(gh.is_file())


class GlobalBehaviorTests(FakeGhFileMapTestCase):
    def test_fake_gh_fail_forces_every_command_to_fail(self) -> None:
        gh = self._write_fake(())
        result = self._run(gh, "api", "repos/o/r/commits/main", FAKE_GH_FAIL="1")
        self.assertNotEqual(result.returncode, 0)

    def test_unsupported_subcommand_fails(self) -> None:
        gh = self._write_fake(())
        result = self._run(gh, "pr", "view", "1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported subcommand", result.stderr)

    def test_invocation_is_logged(self) -> None:
        main_sha = self._write("main_sha", "a" * 40)
        gh = self._write_fake(
            (fake_gh_file_map.FileMapEntry("repos/*/commits/main", "MAIN_SHA_FILE"),)
        )
        self._run(gh, "api", "repos/o/r/commits/main", MAIN_SHA_FILE=str(main_sha))
        self.assertEqual(self._log(), "api repos/o/r/commits/main\n")

    def test_unmatched_path_fails_with_message(self) -> None:
        gh = self._write_fake(())
        result = self._run(gh, "api", "repos/o/r/unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unhandled api path", result.stderr)
        self.assertIn("repos/o/r/unknown", result.stderr)


class TableDispatchTests(FakeGhFileMapTestCase):
    def test_scalar_fixture_served_verbatim(self) -> None:
        main_sha = self._write("main_sha", "b" * 40)
        gh = self._write_fake(
            (fake_gh_file_map.FileMapEntry("repos/*/commits/main", "MAIN_SHA_FILE"),)
        )
        result = self._run(
            gh, "api", "repos/o/r/commits/main", MAIN_SHA_FILE=str(main_sha)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "b" * 40)

    def test_object_fixture_served_verbatim(self) -> None:
        status_issue = self._write_json("status_issue.json", {"number": 1})
        gh = self._write_fake(
            (
                fake_gh_file_map.FileMapEntry(
                    "repos/*/issues/[0-9]*", "STATUS_ISSUE_FILE"
                ),
            )
        )
        result = self._run(
            gh, "api", "repos/o/r/issues/1", STATUS_ISSUE_FILE=str(status_issue)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"number": 1})

    def test_concatenated_json_stream_served_verbatim(self) -> None:
        """A multi-line jq-stream fixture is not valid single-document JSON."""
        stream = self._write(
            "comments.jq", json.dumps({"id": 1}) + "\n" + json.dumps({"id": 2}) + "\n"
        )
        gh = self._write_fake(
            (
                fake_gh_file_map.FileMapEntry(
                    r"repos/*/issues/*/comments\?*", "COMMENTS_FILE"
                ),
            )
        )
        result = self._run(
            gh,
            "api",
            "repos/o/r/issues/1/comments?per_page=100",
            COMMENTS_FILE=str(stream),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, stream.read_text(encoding="utf-8"))

    def test_json_array_fixture_served_via_sequence(self) -> None:
        shas = self._write_json("shas.json", ["sha1", "sha2"])
        gh = self._write_fake(
            (fake_gh_file_map.FileMapEntry("repos/*/commits/main", "MAIN_SHA_FILE"),)
        )
        first = self._run(gh, "api", "repos/o/r/commits/main", MAIN_SHA_FILE=str(shas))
        second = self._run(gh, "api", "repos/o/r/commits/main", MAIN_SHA_FILE=str(shas))
        third = self._run(gh, "api", "repos/o/r/commits/main", MAIN_SHA_FILE=str(shas))
        self.assertEqual(
            (first.stdout, second.stdout, third.stdout), ("sha1", "sha2", "sha2")
        )

    def test_first_matching_pattern_wins(self) -> None:
        specific = self._write("specific", "specific-value")
        general = self._write("general", "general-value")
        gh = self._write_fake(
            (
                fake_gh_file_map.FileMapEntry(
                    r"repos/*/actions/runs\?*status=queued*", "SPECIFIC_FILE"
                ),
                fake_gh_file_map.FileMapEntry(
                    r"repos/*/actions/runs\?*", "GENERAL_FILE"
                ),
            )
        )
        result = self._run(
            gh,
            "api",
            "repos/o/r/actions/runs?status=queued&per_page=100",
            SPECIFIC_FILE=str(specific),
            GENERAL_FILE=str(general),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "specific-value")

        fallback = self._run(
            gh,
            "api",
            "repos/o/r/actions/runs?status=in_progress&per_page=100",
            SPECIFIC_FILE=str(specific),
            GENERAL_FILE=str(general),
        )
        self.assertEqual(fallback.returncode, 0, fallback.stderr)
        self.assertEqual(fallback.stdout, "general-value")

    def test_missing_fixture_without_empty_fails_errors_naturally(self) -> None:
        gh = self._write_fake(
            (fake_gh_file_map.FileMapEntry("repos/*/commits/main", "MAIN_SHA_FILE"),)
        )
        result = self._run(
            gh,
            "api",
            "repos/o/r/commits/main",
            MAIN_SHA_FILE=str(self.fixtures / "missing"),
        )
        self.assertNotEqual(result.returncode, 0)


class EmptyFailsTests(FakeGhFileMapTestCase):
    def test_empty_fixture_fails_when_gated(self) -> None:
        linked = self._write_json("linked.json", {})
        linked.write_text("", encoding="utf-8")
        gh = self._write_fake(
            (
                fake_gh_file_map.FileMapEntry(
                    "repos/*/pulls/comments/[0-9]*",
                    "LINKED_FILE",
                    empty_fails=True,
                ),
            )
        )
        result = self._run(
            gh, "api", "repos/o/r/pulls/comments/9", LINKED_FILE=str(linked)
        )
        self.assertNotEqual(result.returncode, 0)

    def test_missing_fixture_fails_when_gated(self) -> None:
        gh = self._write_fake(
            (
                fake_gh_file_map.FileMapEntry(
                    "repos/*/pulls/comments/[0-9]*",
                    "LINKED_FILE",
                    empty_fails=True,
                ),
            )
        )
        result = self._run(
            gh,
            "api",
            "repos/o/r/pulls/comments/9",
            LINKED_FILE=str(self.fixtures / "missing"),
        )
        self.assertNotEqual(result.returncode, 0)

    def test_nonempty_fixture_served_when_gated(self) -> None:
        linked = self._write_json("linked.json", {"id": 4567})
        gh = self._write_fake(
            (
                fake_gh_file_map.FileMapEntry(
                    "repos/*/pulls/comments/[0-9]*",
                    "LINKED_FILE",
                    empty_fails=True,
                ),
            )
        )
        result = self._run(
            gh, "api", "repos/o/r/pulls/comments/9", LINKED_FILE=str(linked)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"id": 4567})

    def test_empty_json_array_fixture_fails_when_gated(self) -> None:
        linked = self._write_json("linked.json", [])
        gh = self._write_fake(
            (
                fake_gh_file_map.FileMapEntry(
                    "repos/*/pulls/comments/[0-9]*",
                    "LINKED_FILE",
                    empty_fails=True,
                ),
            )
        )
        result = self._run(
            gh, "api", "repos/o/r/pulls/comments/9", LINKED_FILE=str(linked)
        )
        self.assertNotEqual(result.returncode, 0)


class ExtraCasesTests(FakeGhFileMapTestCase):
    EXTRA_CASES = r"""
  search/issues)
    q="$(field_value q || true)"
    page="$(field_value page || true)"
    echo "{\"q\": \"${q}\", \"page\": \"${page:-1}\"}"
    ;;
"""

    def test_extra_case_runs_after_table_miss(self) -> None:
        gh = self._write_fake((), extra_cases=self.EXTRA_CASES)
        result = self._run(
            gh,
            "api",
            "-X",
            "GET",
            "search/issues",
            "-f",
            "q=merged:>=2026-01-01",
            "-f",
            "page=2",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout), {"q": "merged:>=2026-01-01", "page": "2"}
        )

    def test_extra_case_field_value_defaults_when_absent(self) -> None:
        gh = self._write_fake((), extra_cases=self.EXTRA_CASES)
        result = self._run(gh, "api", "-X", "GET", "search/issues")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"q": "", "page": "1"})

    def test_extra_case_field_value_returns_most_recent_occurrence(self) -> None:
        gh = self._write_fake((), extra_cases=self.EXTRA_CASES)
        result = self._run(
            gh,
            "api",
            "-X",
            "GET",
            "search/issues",
            "-f",
            "q=first",
            "-f",
            "q=second",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["q"], "second")

    def test_table_entry_still_wins_over_extra_case(self) -> None:
        main_sha = self._write("main_sha", "c" * 40)
        gh = self._write_fake(
            (fake_gh_file_map.FileMapEntry("repos/*/commits/main", "MAIN_SHA_FILE"),),
            extra_cases=self.EXTRA_CASES,
        )
        result = self._run(
            gh, "api", "repos/o/r/commits/main", MAIN_SHA_FILE=str(main_sha)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "c" * 40)


class KeyFileLoggingTests(FakeGhFileMapTestCase):
    def test_field_file_reference_is_logged_with_content(self) -> None:
        payload = self._write_json("payload.json", {"body": "hello"})
        gh = self._write_fake(())
        self._run(
            gh,
            "api",
            "-X",
            "POST",
            "repos/o/r/issues/1/comments",
            "-f",
            f"body=@{payload}",
        )
        log = self._log()
        self.assertIn(f"--- file: {payload} ---", log)
        self.assertIn('{"body": "hello"}', log)
        self.assertIn("--- end file ---", log)

    def test_plain_field_value_is_not_treated_as_file_reference(self) -> None:
        gh = self._write_fake(())
        self._run(gh, "api", "-f", "q=plain-value")
        self.assertNotIn("--- file:", self._log())


if __name__ == "__main__":
    unittest.main()
