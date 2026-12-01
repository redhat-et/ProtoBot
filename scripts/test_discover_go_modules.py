#!/usr/bin/env python3
"""Tests for scripts/discover_go_modules.py.

The invariant (issue #628): discovery returns every Go module
directory in the tree as sorted, repository-relative POSIX strings,
and never returns the lint-fixture test data. ``tests/gherkin`` must
stay in the result, because a static CI job list once left it
unverified.
"""

from __future__ import annotations

import io
import os
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import PurePosixPath
from unittest.mock import patch

if __package__:
    from scripts import discover_go_modules as discovery
else:
    import discover_go_modules as discovery


class ModuleDirsTests(unittest.TestCase):
    def test_sorts_repository_relative_posix_paths(self) -> None:
        """Sort module directories from an unsorted input list."""
        self.assertEqual(
            ["a-module", "drafting-table", "tests/gherkin", "wms"],
            discovery.module_dirs(
                [
                    "wms/go.mod",
                    "tests/gherkin/go.mod",
                    "a-module/go.mod",
                    "drafting-table/go.mod",
                ]
            ),
        )

    def test_root_go_mod_yields_the_repository_root(self) -> None:
        """Map a root go.mod to '.', which actions accept as a path."""
        self.assertEqual(["."], discovery.module_dirs(["go.mod"]))

    def test_excludes_the_lint_fixture_module(self) -> None:
        """Keep tests/lint/fixtures out of the CI matrix."""
        self.assertNotIn(
            "tests/lint/fixtures",
            discovery.module_dirs(["tests/lint/fixtures/go.mod", "wms/go.mod"]),
        )

    def test_excludes_modules_below_the_lint_fixture(self) -> None:
        """A nested fixture module must not silently join the matrix."""
        self.assertEqual(
            ["wms"],
            discovery.module_dirs(["tests/lint/fixtures/nested/go.mod", "wms/go.mod"]),
        )

    def test_does_not_exclude_a_sibling_of_the_lint_fixture(self) -> None:
        """A naive prefix match must not drop tests/lint/fixtures-extra."""
        self.assertEqual(
            ["tests/lint/fixtures-extra"],
            discovery.module_dirs(["tests/lint/fixtures-extra/go.mod"]),
        )

    def test_excludes_vendored_go_mod(self) -> None:
        """Keep a vendored go.mod out of the result."""
        for path in ("vendor/go.mod", "a/vendor/go.mod", "vendor/b/go.mod"):
            with self.subTest(path=path):
                self.assertEqual([], discovery.module_dirs([path]))

    def test_skips_a_file_that_only_ends_with_go_mod(self) -> None:
        """The *go.mod pathspec must not match tools/backup-go.mod."""
        self.assertEqual([], discovery.module_dirs(["tools/backup-go.mod"]))

    def test_empty_input_returns_empty_list(self) -> None:
        self.assertEqual([], discovery.module_dirs([]))


class MainTests(unittest.TestCase):
    def test_prints_one_json_line_and_exits_zero(self) -> None:
        # discover_modules returns a sorted list, so main prints it
        # back unchanged as one JSON line.
        with (
            patch.object(
                discovery, "discover_modules", return_value=["validator", "wms"]
            ),
            redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(0, discovery.main())
        self.assertEqual('["validator", "wms"]\n', stdout.getvalue())

    def test_empty_discovery_exits_one_with_stderr_diagnostic(self) -> None:
        """An empty matrix is a failure, not a silent no-op."""
        with (
            patch.object(discovery, "discover_modules", return_value=[]),
            redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(1, discovery.main())
        self.assertIn("no Go modules discovered", stderr.getvalue())

    def test_rejects_a_module_directory_with_a_newline(self) -> None:
        """A newline in a module name fails before the matrix is printed."""
        with (
            patch.object(discovery, "discover_modules", return_value=["a\nb"]),
            redirect_stdout(io.StringIO()) as stdout,
            redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(1, discovery.main())
        diagnostic = stderr.getvalue()
        self.assertEqual("", stdout.getvalue())
        self.assertNotIn("\n", diagnostic.rstrip("\n"))
        self.assertIn("a\\nb", diagnostic)
        self.assertIn("must not contain a newline or carriage return", diagnostic)

    def test_missing_git_exits_one_with_diagnostic(self) -> None:
        with (
            patch.object(
                discovery.subprocess, "run", side_effect=FileNotFoundError("git")
            ),
            redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(1, discovery.main())
        self.assertIn("git not found on PATH", stderr.getvalue())

    def test_git_failure_exits_one_with_diagnostic(self) -> None:
        error = subprocess.CalledProcessError(
            128, "git", stderr=b"fatal: not a git repository"
        )
        with (
            patch.object(discovery.subprocess, "run", side_effect=error),
            redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(1, discovery.main())
        self.assertIn("git ls-files failed with exit status 128", stderr.getvalue())
        self.assertIn("fatal: not a git repository", stderr.getvalue())


class GitCommandTests(unittest.TestCase):
    def test_discovers_untracked_non_ignored_modules(self) -> None:
        """The git command reads cached and untracked, non-ignored paths."""
        result = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"a/go.mod\0b/go.mod\0"
        )
        with patch.object(discovery.subprocess, "run", return_value=result) as run:
            discovery.discover_modules()
        argv = run.call_args.args[0]
        documented = (
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "*go.mod",
        )
        for argument in documented:
            with self.subTest(argument=argument):
                self.assertIn(argument, argv)
        self.assertEqual("--", argv[-2])
        self.assertEqual("*go.mod", argv[-1])

    def test_parses_nul_delimited_git_output(self) -> None:
        """Split NUL-delimited stdout and sort the module directories."""
        result = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"b/go.mod\0a/go.mod\0"
        )
        with patch.object(discovery.subprocess, "run", return_value=result):
            self.assertEqual(["a", "b"], discovery.discover_modules())

    def test_decodes_a_non_utf8_path_with_the_file_system_codec(self) -> None:
        """A non-UTF-8 path decodes through os.fsdecode without a raise."""
        result = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=b"caf\xe9/go.mod\0"
        )
        with patch.object(discovery.subprocess, "run", return_value=result):
            self.assertEqual([os.fsdecode(b"caf\xe9")], discovery.discover_modules())


class RepositoryRegressionTests(unittest.TestCase):
    # The modules that exist today. A new module must not fail this test,
    # so the tuple is a guard, not the complete roster.
    CURRENT_MODULES = (
        "drafting-table",
        "source-control-manager",
        "tests/gherkin",
        "validator",
        "wms",
    )

    def test_excluded_modules_stays_at_the_lint_fixture_only(self) -> None:
        # An added entry removes a module from CI, so a change needs an
        # issue.
        self.assertEqual(("tests/lint/fixtures",), discovery.EXCLUDED_MODULES)

    def test_discovery_covers_the_tracked_modules(self) -> None:
        """No tracked module is missing, and the fixture stays out."""
        listing = subprocess.run(
            [
                "git",
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
                "--",
                "*go.mod",
            ],
            cwd=discovery.REPO_ROOT,
            capture_output=True,
            check=True,
        )
        expected: set[str] = set()
        for entry in listing.stdout.split(b"\0"):
            if not entry:
                continue
            path = PurePosixPath(os.fsdecode(entry))
            directory = str(path.parent)
            if path.name != "go.mod" or "vendor" in path.parts:
                continue
            if directory == "tests/lint/fixtures" or directory.startswith(
                "tests/lint/fixtures/"
            ):
                continue
            expected.add(directory)
        discovered = set(discovery.discover_modules())
        self.assertEqual(expected, discovered)
        for module in self.CURRENT_MODULES:
            with self.subTest(module=module):
                self.assertIn(module, discovered)
        self.assertNotIn("tests/lint/fixtures", discovered)

    def test_discovery_covers_the_gherkin_module(self) -> None:
        """The real tree keeps tests/gherkin in the result (issue #628)."""
        self.assertIn("tests/gherkin", discovery.discover_modules())


if __name__ == "__main__":
    unittest.main()
