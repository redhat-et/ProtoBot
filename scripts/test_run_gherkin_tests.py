from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from scripts import run_gherkin_tests as wrapper
else:
    import run_gherkin_tests as wrapper


class RunTest(unittest.TestCase):
    def test_runs_runner_then_extractor_and_prints_report(self) -> None:
        report_json = '[{"requirement_id": "REQ-CLI-00001"}]\n'
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "./cmd/run-features" in cmd:
                return subprocess.CompletedProcess(cmd, returncode=0)
            return subprocess.CompletedProcess(
                cmd, returncode=0, stdout=report_json, stderr=""
            )

        with (
            patch("subprocess.run", side_effect=fake_run),
            patch("sys.stdout") as stdout,
        ):
            rc = wrapper.run("features", out=None)

        self.assertEqual(0, rc)
        stdout.write.assert_called_once_with(report_json)
        self.assertEqual(2, len(calls))
        self.assertIn("./cmd/run-features", calls[0])
        self.assertIn("./cmd/extract-req-tags", calls[1])
        # Both commands see the same report path and features selector.
        runner_report = next(a for a in calls[0] if a.startswith("--report="))
        extractor_report = next(a for a in calls[1] if a.startswith("--report="))
        self.assertEqual(
            runner_report.split("=", 1)[1], extractor_report.split("=", 1)[1]
        )
        self.assertIn("--features=features", calls[0])
        self.assertIn("--features=features", calls[1])

    def test_propagates_runner_failure_exit_code(self) -> None:
        def fake_run(cmd, **kwargs):
            if "./cmd/run-features" in cmd:
                return subprocess.CompletedProcess(cmd, returncode=1)
            return subprocess.CompletedProcess(
                cmd, returncode=0, stdout="[]\n", stderr=""
            )

        with patch("subprocess.run", side_effect=fake_run), patch("sys.stdout"):
            rc = wrapper.run("features", out=None)

        self.assertEqual(1, rc)

    def test_extractor_failure_returns_one_and_writes_stderr(self) -> None:
        def fake_run(cmd, **kwargs):
            if "./cmd/run-features" in cmd:
                return subprocess.CompletedProcess(cmd, returncode=0)
            return subprocess.CompletedProcess(
                cmd, returncode=1, stdout="", stderr="boom\n"
            )

        with (
            patch("subprocess.run", side_effect=fake_run),
            patch("sys.stderr") as stderr,
        ):
            rc = wrapper.run("features", out=None)

        self.assertEqual(1, rc)
        stderr.write.assert_called_once_with("boom\n")

    def test_writes_report_to_out_path_instead_of_stdout(self) -> None:
        report_json = '[{"requirement_id": "REQ-CLI-00001"}]\n'

        def fake_run(cmd, **kwargs):
            if "./cmd/run-features" in cmd:
                return subprocess.CompletedProcess(cmd, returncode=0)
            return subprocess.CompletedProcess(
                cmd, returncode=0, stdout=report_json, stderr=""
            )

        with (
            patch("subprocess.run", side_effect=fake_run),
            patch.object(Path, "write_text") as write_text,
            patch("sys.stdout") as stdout,
        ):
            rc = wrapper.run("features", out=Path("/tmp/report.json"))

        self.assertEqual(0, rc)
        write_text.assert_called_once_with(report_json)
        stdout.write.assert_not_called()

    def test_out_write_error_returns_one_and_writes_stderr(self) -> None:
        report_json = '[{"requirement_id": "REQ-CLI-00001"}]\n'

        def fake_run(cmd, **kwargs):
            if "./cmd/run-features" in cmd:
                return subprocess.CompletedProcess(cmd, returncode=0)
            return subprocess.CompletedProcess(
                cmd, returncode=0, stdout=report_json, stderr=""
            )

        with (
            patch("subprocess.run", side_effect=fake_run),
            patch.object(Path, "write_text", side_effect=OSError("disk full")),
            patch("sys.stderr") as stderr,
            patch("sys.stdout") as stdout,
        ):
            rc = wrapper.run("features", out=Path("/tmp/report.json"))

        self.assertEqual(1, rc)
        self.assertTrue(
            any("failed writing" in str(c) for c in stderr.write.call_args_list)
        )
        stdout.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
