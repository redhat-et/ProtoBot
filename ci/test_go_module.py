#!/usr/bin/env python3
"""Unit tests for ``ci/go_module.py``.

The tests use a temporary module tree and a fake command runner, so they
need no real Go toolchain.
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

CI_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(CI_DIR))

import go_module


def _completed(command, returncode: int = 0, stdout: str = "", stderr: str = ""):
    """Return a fake completed process."""
    return go_module.subprocess.CompletedProcess(
        args=command, returncode=returncode, stdout=stdout, stderr=stderr
    )


def _make_module(root: Path, name: str = "module", vendor: bool = False) -> Path:
    """Create a module directory with a go.mod and one Go file."""
    module = root / name
    module.mkdir(parents=True)
    (module / "go.mod").write_text("module example.invalid/module\n", encoding="utf-8")
    (module / "main.go").write_text("package main\n", encoding="utf-8")
    if vendor:
        (module / "vendor").mkdir()
    return module


class ValidateModulePathTests(unittest.TestCase):
    def test_valid_module_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            module = _make_module(root, "validator")
            self.assertEqual(
                module.resolve(), go_module.validate_module_path(root, "validator")
            )

    def test_invalid_module_paths(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            tempfile.TemporaryDirectory() as outside_tmp,
        ):
            root = Path(tmp)
            _make_module(root, "module")
            outside = Path(outside_tmp)
            (outside / "go.mod").write_text("module outside\n", encoding="utf-8")
            link = root / "outside-link"
            link.symlink_to(outside, target_is_directory=True)
            cases = (
                "",
                "   ",
                "bad\nname",
                "bad\rname",
                "/absolute",
                "../module",
                "module/../module",
                "missing",
                "outside-link",
            )
            for module in cases:
                with (
                    self.subTest(module=module),
                    self.assertRaises(go_module.ModuleError),
                ):
                    go_module.validate_module_path(root, module)


class RunChecksTests(unittest.TestCase):
    def _run(self, root: Path, module: str = "module", **kwargs):
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = go_module.run_checks(
            root,
            module,
            stdout=stdout,
            stderr=stderr,
            **kwargs,
        )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_runs_the_steps_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_module(root)
            calls: list[list[str]] = []

            def run(command, **_kwargs):
                calls.append(command)
                return _completed(command)

            code, _stdout, _stderr = self._run(
                root,
                run=run,
                which=lambda _name: "/tools/golangci-lint",
            )

        self.assertEqual(0, code)
        self.assertEqual(
            [
                ["go", "mod", "download"],
                ["gofmt", "-l", "--", "main.go"],
                ["/tools/golangci-lint", "run", "--timeout=5m"],
                ["go", "vet", "./..."],
                ["go", "test", "-v", "./..."],
            ],
            calls,
        )

    def test_gofmt_failure_prints_the_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_module(root)

            def run(command, **kwargs):
                if command[0] == "gofmt":
                    self.assertTrue(kwargs["capture_output"])
                    return _completed(command, stdout="main.go\n")
                return _completed(command)

            code, stdout, _stderr = self._run(
                root,
                run=run,
                which=lambda _name: "/tools/golangci-lint",
            )

        self.assertEqual(1, code)
        self.assertIn("These files need gofmt:", stdout)
        self.assertIn("main.go", stdout)

    def test_vendor_checks_run_only_when_vendor_exists(self) -> None:
        for vendor, expected in ((False, False), (True, True)):
            with self.subTest(vendor=vendor), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _make_module(root, vendor=vendor)
                calls: list[list[str]] = []

                def run(command, calls=calls, **_kwargs):
                    calls.append(command)
                    return _completed(command)

                code, _stdout, _stderr = self._run(
                    root,
                    run=run,
                    which=lambda _name: "/tools/golangci-lint",
                )

                self.assertEqual(0, code)
                self.assertEqual(
                    expected,
                    ["go", "mod", "vendor"] in calls,
                )
                if vendor:
                    vendor_at = calls.index(["go", "mod", "vendor"])
                    self.assertEqual(
                        ["git", "diff", "--exit-code", "--", "vendor/"],
                        calls[vendor_at + 1],
                    )
                    self.assertEqual(
                        ["git", "status", "--porcelain", "--", "vendor/"],
                        calls[vendor_at + 2],
                    )

    def test_missing_golangci_lint_is_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_module(root)

            def run(command, **_kwargs):
                return _completed(command)

            code, _stdout, stderr = self._run(
                root,
                run=run,
                which=lambda _name: None,
            )

        self.assertEqual(1, code)
        self.assertIn("golangci-lint not found", stderr)

    def test_command_failure_propagates_in_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_module(root)
            calls: list[list[str]] = []

            def run(command, **_kwargs):
                calls.append(command)
                if command[:2] == ["go", "vet"]:
                    return _completed(command, returncode=1)
                return _completed(command)

            code, _stdout, _stderr = self._run(
                root,
                run=run,
                which=lambda _name: "/tools/golangci-lint",
            )

        self.assertEqual(1, code)
        self.assertIn(["go", "vet", "./..."], calls)
        self.assertNotIn(["go", "test", "-v", "./..."], calls)

    def test_gofmt_failure_stops_before_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _make_module(root)
            calls: list[list[str]] = []

            def run(command, **kwargs):
                calls.append(command)
                if command[0] == "gofmt":
                    return _completed(command, returncode=1, stderr="gofmt failed\n")
                return _completed(command)

            code, _stdout, stderr = self._run(
                root,
                run=run,
                which=lambda _name: "/tools/golangci-lint",
            )

        self.assertEqual(1, code)
        self.assertIn("gofmt failed", stderr)
        self.assertFalse(any(command[0].endswith("golangci-lint") for command in calls))


if __name__ == "__main__":
    unittest.main()
