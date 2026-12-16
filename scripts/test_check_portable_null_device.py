from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from scripts import check_portable_null_device as checker
else:
    import check_portable_null_device as checker


class CheckTests(unittest.TestCase):
    def test_no_files_skips_the_go_tool(self) -> None:
        """Do not start Go when there is nothing to check."""
        with mock.patch.object(checker.subprocess, "run") as run:
            self.assertEqual(0, checker.check([]))
        run.assert_not_called()

    def test_non_go_files_skip_the_go_tool(self) -> None:
        """Ignore non-Go arguments instead of passing them to the tool."""
        with mock.patch.object(checker.subprocess, "run") as run:
            self.assertEqual(0, checker.check(["notes.txt", "script.py"]))
        run.assert_not_called()

    def test_go_test_files_are_passed_to_the_go_tool(self) -> None:
        """Pass ``_test.go`` files to the checker; they are not exempt."""
        completed = subprocess.CompletedProcess([], 0)
        with mock.patch.object(
            checker.subprocess, "run", return_value=completed
        ) as run:
            self.assertEqual(0, checker.check(["pkg/a_test.go"]))
        command = run.call_args.args[0]
        self.assertEqual([str(Path("pkg/a_test.go").resolve())], command[5:])

    def test_go_files_are_resolved_and_filtered(self) -> None:
        """Pass only absolute .go paths to ``go run`` from the module dir."""
        completed = subprocess.CompletedProcess([], 0)
        with mock.patch.object(
            checker.subprocess, "run", return_value=completed
        ) as run:
            self.assertEqual(0, checker.check(["pkg/a.go", "notes.txt"]))
        command = run.call_args.args[0]
        self.assertEqual(
            ["go", "run", "-C", str(checker.TOOL_DIR), "."],
            command[:5],
        )
        self.assertEqual([str(Path("pkg/a.go").resolve())], command[5:])

    def test_go_workspace_is_disabled(self) -> None:
        """Run the module standalone so go.work does not apply."""
        completed = subprocess.CompletedProcess([], 0)
        with mock.patch.object(
            checker.subprocess, "run", return_value=completed
        ) as run:
            checker.check(["a.go"])
        self.assertEqual("off", run.call_args.kwargs["env"]["GOWORK"])

    def test_tool_exit_code_is_propagated(self) -> None:
        """Return the Go tool's failure status unchanged."""
        completed = subprocess.CompletedProcess([], 1)
        with mock.patch.object(checker.subprocess, "run", return_value=completed):
            self.assertEqual(1, checker.check(["a.go"]))

    def test_missing_go_reports_error_and_fails(self) -> None:
        """Fail with a diagnostic when ``go`` is not on PATH."""
        buffer = io.StringIO()
        with (
            mock.patch.object(
                checker.subprocess, "run", side_effect=FileNotFoundError("go")
            ),
            contextlib.redirect_stderr(buffer),
        ):
            result = checker.check(["a.go"])
        self.assertEqual(1, result)
        self.assertIn("go not found on PATH", buffer.getvalue())


@unittest.skipUnless(
    any(
        (Path(directory) / "go").is_file()
        for directory in os.environ.get("PATH", "").split(os.pathsep)
    ),
    "go toolchain not on PATH",
)
class EndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        """Create an isolated directory for writing fixture Go files."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)

    def write_go(self, name: str, content: str) -> str:
        """Write *content* to *name* under the fixture root; return its path."""
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        return str(path)

    def test_violation_fails_with_diagnostic(self) -> None:
        """Run the real tool and fail on a hardcoded null device."""
        path = self.write_go("bad.go", 'package p\nvar _ = "a=/dev/null"\n')
        result = subprocess.run(
            ["python3", str(Path(checker.__file__)), path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(1, result.returncode)
        self.assertIn("os.DevNull", result.stdout)
        self.assertIn(path, result.stdout)

    def test_conforming_file_passes(self) -> None:
        """Run the real tool and pass a file using os.DevNull."""
        path = self.write_go("ok.go", "package p\nvar _ = os.DevNull\n")
        self.assertEqual(0, checker.check([path]))

    def test_test_go_file_violation_fails_with_diagnostic(self) -> None:
        """A ``_test.go`` fixture is no longer exempt from enforcement."""
        path = self.write_go(
            "bad_test.go", 'package p\nvar _ = "GIT_CONFIG_GLOBAL=/dev/null"\n'
        )
        result = subprocess.run(
            ["python3", str(Path(checker.__file__)), path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(1, result.returncode)
        self.assertIn("os.DevNull", result.stdout)
        self.assertIn(path, result.stdout)

    def test_test_go_file_with_pragma_passes(self) -> None:
        """A ``_test.go`` fixture suppressed with the pragma still passes."""
        path = self.write_go(
            "ok_test.go",
            'package p\n// portability:allow-null-device\nvar _ = "/dev/null"\n',
        )
        self.assertEqual(0, checker.check([path]))


class MainTests(unittest.TestCase):
    def test_main_returns_check_result(self) -> None:
        """Exit 0 via main() when no files are given."""
        self.assertEqual(0, checker.main([]))

    def test_main_rejects_unknown_flags(self) -> None:
        """Exit 2 on an unrecognized option, as argparse does."""
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as raised,
        ):
            checker.main(["--bogus-flag"])
        self.assertEqual(2, raised.exception.code)


if __name__ == "__main__":
    unittest.main()
