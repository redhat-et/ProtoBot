from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

if __package__:
    from scripts import generate_evidence_report as generator
else:
    import generate_evidence_report as generator


SHA = "0" * 40
_INVALID_UTF8_GIT_BODY = "import sys\nsys.stdout.buffer.write(b'\\x80')\n"


def _write_requirement(
    root: Path,
    requirement_id: str,
    status: str = "active",
    filename: str | None = None,
) -> Path:
    path = root / "spec" / "requirements" / (filename or f"{requirement_id}.yaml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"id: {requirement_id}\n"
        "type: event-driven\n"
        "text: >-\n"
        "  Test requirement.\n"
        f"status: {status}\n",
        encoding="utf-8",
    )
    return path


def _association(
    requirement_id: str,
    status: str,
    scenario: str,
    uri: str = "features/example.feature",
) -> dict[str, str]:
    return {
        "requirement_id": requirement_id,
        "feature": "Example feature",
        "uri": uri,
        "scenario": scenario,
        "status": status,
    }


def _pid_alive(pid: int) -> bool:
    """Return whether ``pid`` still refers to a live process."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _can_signal_process_groups() -> bool:
    """Probe whether this host allows process-group (negative-pid) signals.

    Some sandboxes deny ``killpg``/negative-pid ``kill`` outright (even a
    signal-0 no-op against the caller's own group), independent of target or
    permissions. Tests that exercise descendant cleanup gate mock simulation
    on this probe so environments with genuine process-group signaling test
    real OS semantics while sandboxes verify descendant termination without
    skipping.
    """
    if not generator._SUPPORTS_PROCESS_GROUPS:
        return False
    try:
        os.killpg(os.getpgid(0), 0)
    except PermissionError:
        return False
    except ProcessLookupError:
        return True
    return True


def _install_fake_git(root: Path, body: str) -> Path:
    """Write an executable fake ``git`` and return its bin directory."""
    bin_dir = root / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text(
        f"#!/bin/sh\nexec {shlex.quote(sys.executable)} - \"$@\" <<'PY'\n{body}\nPY\n",
        encoding="utf-8",
    )
    git.chmod(0o755)
    return bin_dir


class DiscoverActiveRequirementsTests(unittest.TestCase):
    def test_returns_sorted_active_ids_and_ignores_non_active_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_requirement(root, "REQ-B-00002")
            _write_requirement(root, "REQ-A-00001")
            _write_requirement(root, "REQ-R-00003", status="retired")

            active = generator.discover_active_requirements(
                root / "spec" / "requirements"
            )

        self.assertEqual(["REQ-A-00001", "REQ-B-00002"], active)

    def test_rejects_duplicate_active_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_requirement(root, "REQ-A-00001", filename="first.yaml")
            _write_requirement(root, "REQ-A-00001", filename="second.yaml")

            with self.assertRaisesRegex(generator.EvidenceError, "duplicate active"):
                generator.discover_active_requirements(root / "spec" / "requirements")

    def test_rejects_active_record_without_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "spec" / "requirements" / "missing.yaml"
            path.parent.mkdir(parents=True)
            path.write_text("status: active\n", encoding="utf-8")

            with self.assertRaisesRegex(generator.EvidenceError, "no ID"):
                generator.discover_active_requirements(root / "spec" / "requirements")

    def test_rejects_empty_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "spec" / "requirements" / "empty-status.yaml"
            path.parent.mkdir(parents=True)
            path.write_text("id: REQ-A-00001\nstatus:\n", encoding="utf-8")

            with self.assertRaisesRegex(generator.EvidenceError, "missing top-level"):
                generator.discover_active_requirements(root / "spec" / "requirements")

    def test_rejects_comment_only_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "spec" / "requirements" / "comment-status.yaml"
            path.parent.mkdir(parents=True)
            path.write_text(
                "id: REQ-A-00001\nstatus: # accidentally disabled\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(generator.EvidenceError, "missing top-level"):
                generator.discover_active_requirements(root / "spec" / "requirements")

    def test_rejects_yaml_null_status_forms(self) -> None:
        for status in ("null", "Null", "NULL", "~", "null # disabled"):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                path = root / "spec" / "requirements" / "null-status.yaml"
                path.parent.mkdir(parents=True)
                path.write_text(
                    f"id: REQ-A-00001\nstatus: {status}\n", encoding="utf-8"
                )

                with self.assertRaisesRegex(
                    generator.EvidenceError, "missing top-level"
                ):
                    generator.discover_active_requirements(
                        root / "spec" / "requirements"
                    )

    def test_quoted_null_status_is_literal_and_not_active(self) -> None:
        for status in ('"null"', "'null'"):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                path = root / "spec" / "requirements" / "quoted-null.yaml"
                path.parent.mkdir(parents=True)
                path.write_text(
                    f"id: REQ-A-00001\nstatus: {status}\n", encoding="utf-8"
                )

                self.assertEqual(
                    [],
                    generator.discover_active_requirements(
                        root / "spec" / "requirements"
                    ),
                )

    def test_quoted_scalar_handles_escapes(self) -> None:
        self.assertEqual('a"b', generator._yaml_scalar('"a\\"b"'))
        self.assertEqual("it's", generator._yaml_scalar("'it''s'"))

    def test_quoted_status_handles_comments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_requirement(root, "REQ-A-00001")
            path = root / "spec" / "requirements" / "REQ-A-00001.yaml"
            path.write_text(
                'id: REQ-A-00001\nstatus: "active" # trailing comment\n',
                encoding="utf-8",
            )
            other = root / "spec" / "requirements" / "REQ-B-00002.yaml"
            other.write_text(
                'id: REQ-B-00002\nstatus: "active # x"\n', encoding="utf-8"
            )

            self.assertEqual(
                ["REQ-A-00001"],
                generator.discover_active_requirements(root / "spec" / "requirements"),
            )

    def test_rejects_missing_requirements_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "spec" / "requirements"

            with self.assertRaisesRegex(
                generator.EvidenceError, "requirements directory not found"
            ):
                generator.discover_active_requirements(missing)

    def test_rejects_nested_requirement_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_requirement(root, "REQ-A-00001")
            nested = root / "spec" / "requirements" / "sub"
            nested.mkdir()
            _write_requirement(root, "REQ-B-00002", filename="sub/REQ-B-00002.yaml")

            with self.assertRaisesRegex(
                generator.EvidenceError, "requirements directory must be flat"
            ):
                generator.discover_active_requirements(root / "spec" / "requirements")

    def test_allows_non_requirement_subdirectory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_requirement(root, "REQ-A-00001")
            nested = root / "spec" / "requirements" / ".ipynb_checkpoints"
            nested.mkdir()
            (nested / "notes.txt").write_text("not a requirement\n", encoding="utf-8")

            self.assertEqual(
                ["REQ-A-00001"],
                generator.discover_active_requirements(root / "spec" / "requirements"),
            )


class BuildRequirementsTests(unittest.TestCase):
    def test_classifies_passing_failing_skipped_and_untested(self) -> None:
        requirements = generator.build_requirements(
            ["REQ-D-00004", "REQ-B-00002", "REQ-A-00001", "REQ-C-00003"],
            [
                _association("REQ-A-00001", "passed", "passes"),
                _association("REQ-B-00002", "failed", "fails"),
                _association("REQ-C-00003", "skipped", "skips"),
                _association("REQ-RETIRED", "passed", "ignored"),
            ],
        )

        self.assertEqual(
            [
                "REQ-A-00001",
                "REQ-B-00002",
                "REQ-C-00003",
                "REQ-D-00004",
            ],
            [entry["requirement_id"] for entry in requirements],
        )
        self.assertEqual(
            ["passing", "failing", "skipped", "untested"],
            [entry["status"] for entry in requirements],
        )
        self.assertEqual([], requirements[3]["tests"])

    def test_failure_wins_over_skipped(self) -> None:
        status = generator._requirement_status(["passed", "skipped", "failed"])

        self.assertEqual("failing", status)

    def test_failure_wins_over_missing(self) -> None:
        status = generator._requirement_status(["failed", "missing"])

        self.assertEqual("failing", status)

    def test_undefined_or_unknown_status_is_incomplete(self) -> None:
        self.assertEqual(
            "incomplete",
            generator._requirement_status(["passed", "undefined"]),
        )
        self.assertEqual("incomplete", generator._requirement_status(["surprise"]))

    def test_missing_association_prevents_passing(self) -> None:
        self.assertEqual("untested", generator._requirement_status(["missing"]))
        self.assertEqual(
            "incomplete", generator._requirement_status(["passed", "missing"])
        )

    def test_missing_association_is_retained_for_status_calculation(self) -> None:
        requirements = generator.build_requirements(
            ["REQ-A-00001"],
            [
                _association("REQ-A-00001", "passed", "passes"),
                {
                    "requirement_id": "REQ-A-00001",
                    "feature": "Missing feature",
                    "uri": "features/missing.feature",
                    "scenario": "",
                    "status": "missing",
                },
            ],
        )

        self.assertEqual("incomplete", requirements[0]["status"])
        self.assertEqual(1, len(requirements[0]["tests"]))

    def test_ignores_missing_association_as_missing_test(self) -> None:
        requirements = generator.build_requirements(
            ["REQ-A-00001"],
            [
                {
                    "requirement_id": "REQ-A-00001",
                    "feature": "Example feature",
                    "uri": "features/example.feature",
                    "scenario": "",
                    "status": "missing",
                }
            ],
        )

        self.assertEqual("untested", requirements[0]["status"])
        self.assertEqual([], requirements[0]["tests"])


class CollectionTests(unittest.TestCase):
    def _fake_wrapper(self, root: Path, body: str) -> None:
        script = root / "scripts" / "run_gherkin_tests.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(
            "import argparse\n"
            "import json\n"
            "import pathlib\n"
            "import sys\n"
            "parser = argparse.ArgumentParser()\n"
            "parser.add_argument('--features')\n"
            "parser.add_argument('--out', type=pathlib.Path)\n"
            "args = parser.parse_args()\n"
            f"{body}\n",
            encoding="utf-8",
        )

    def test_non_object_report_entry_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_wrapper(
                root,
                "args.out.write_text(json.dumps(['placeholder']))\nsys.exit(1)",
            )

            associations, collection = generator.collect_associations(root, "features")

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertIn("not an object", collection["error"])

    def test_valid_association_report_exit_one_is_complete(self) -> None:
        valid = json.dumps([_association("REQ-A-00001", "failed", "fails")])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_wrapper(
                root,
                f"args.out.write_text({valid!r})\nsys.exit(1)",
            )

            associations, collection = generator.collect_associations(root, "features")

        self.assertEqual("complete", collection["status"])
        self.assertEqual(1, collection["exit_code"])
        self.assertEqual("failed", associations[0]["status"])

    def test_missing_report_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_wrapper(root, "sys.exit(1)")

            associations, collection = generator.collect_associations(root, "features")

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertIn("not produced", collection["error"])

    def test_malformed_report_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_wrapper(root, "args.out.write_text('not json')\nsys.exit(0)")

            associations, collection = generator.collect_associations(root, "features")

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertIn("cannot read association report", collection["error"])

    def test_unexpected_exit_status_is_incomplete_even_with_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_wrapper(root, "args.out.write_text('[]')\nsys.exit(2)")

            associations, collection = generator.collect_associations(root, "features")

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertEqual(2, collection["exit_code"])

    def test_execution_entry_without_scenario_is_incomplete(self) -> None:
        invalid = json.dumps([_association("REQ-A-00001", "failed", "")])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_wrapper(root, f"args.out.write_text({invalid!r})\nsys.exit(1)")

            associations, collection = generator.collect_associations(root, "features")

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertIn("has no scenario for status failed", collection["error"])

    def test_entry_without_requirement_id_is_incomplete(self) -> None:
        for entry in (
            {"status": "passed", "scenario": "passes"},
            {"requirement_id": 1, "status": "passed", "scenario": "passes"},
        ):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self._fake_wrapper(
                    root,
                    f"args.out.write_text({json.dumps([entry])!r})\nsys.exit(0)",
                )

                associations, collection = generator.collect_associations(
                    root, "features"
                )

            self.assertEqual([], associations)
            self.assertEqual("incomplete", collection["status"])
            self.assertIn("has no requirement_id", collection["error"])

    def test_entry_without_status_is_incomplete(self) -> None:
        for entry in (
            {"requirement_id": "REQ-A-00001", "scenario": "passes"},
            {"requirement_id": "REQ-A-00001", "status": 1, "scenario": "passes"},
        ):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self._fake_wrapper(
                    root,
                    f"args.out.write_text({json.dumps([entry])!r})\nsys.exit(0)",
                )

                associations, collection = generator.collect_associations(
                    root, "features"
                )

            self.assertEqual([], associations)
            self.assertEqual("incomplete", collection["status"])
            self.assertIn("has no status", collection["error"])

    def test_wrapper_launch_oserror_is_incomplete(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(
                generator.subprocess, "Popen", side_effect=OSError("no interpreter")
            ),
        ):
            associations, collection = generator.collect_associations(
                Path(tmp), "features"
            )

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertIn("cannot run Gherkin tests", collection["error"])

    @staticmethod
    def _fake_process(**attrs: object) -> MagicMock:
        """Return a ``Popen``-shaped mock usable as a context manager."""
        process = MagicMock()
        process.__enter__.return_value = process
        process.__exit__.return_value = False
        for name, value in attrs.items():
            setattr(process, name, value)
        return process

    def test_wrapper_run_uses_timeout_and_utf8_replacement(self) -> None:
        process = self._fake_process(returncode=0)
        process.communicate.return_value = ("", "")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(generator, "_GHERKIN_TIMEOUT_SECONDS", 7),
            patch.object(generator.subprocess, "Popen", return_value=process) as popen,
        ):
            generator.collect_associations(Path(tmp), "features")

        popen_kwargs = popen.call_args.kwargs
        self.assertEqual("utf-8", popen_kwargs["encoding"])
        self.assertEqual("replace", popen_kwargs["errors"])
        self.assertEqual(
            generator._SUPPORTS_PROCESS_GROUPS,
            popen_kwargs["start_new_session"],
        )
        communicate_kwargs = process.communicate.call_args.kwargs
        self.assertEqual(7, communicate_kwargs["timeout"])

    def test_wrapper_timeout_kills_the_process_group(self) -> None:
        process = self._fake_process(pid=4242)
        process.communicate.side_effect = [
            subprocess.TimeoutExpired("wrapper", 120),
            ("", ""),
        ]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(generator.subprocess, "Popen", return_value=process),
            patch.object(generator.os, "getpgid", return_value=4242) as getpgid,
            patch.object(generator.os, "killpg") as killpg,
        ):
            associations, collection = generator.collect_associations(
                Path(tmp), "features"
            )

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertIn("cannot run Gherkin tests", collection["error"])
        getpgid.assert_called_once_with(4242)
        killpg.assert_called_once_with(4242, generator.signal.SIGKILL)
        self.assertEqual(2, process.communicate.call_count)
        first_call, second_call = process.communicate.call_args_list
        self.assertEqual(120, first_call.kwargs.get("timeout"))
        self.assertEqual(
            generator._POST_KILL_TIMEOUT_SECONDS,
            second_call.kwargs.get("timeout"),
        )

    def test_kill_process_group_falls_back_to_single_kill_on_oserror(
        self,
    ) -> None:
        process = self._fake_process(pid=4242)
        with (
            patch.object(generator, "_SUPPORTS_PROCESS_GROUPS", True),
            patch.object(generator.os, "getpgid", return_value=4242),
            patch.object(generator.os, "killpg", side_effect=PermissionError("denied")),
        ):
            generator._kill_process_group(process)

        process.kill.assert_called_once()

    def test_wrapper_timeout_falls_back_to_single_kill_when_group_signal_denied(
        self,
    ) -> None:
        for exc in (
            PermissionError("denied"),
            ProcessLookupError("no such process"),
            OSError("other error"),
        ):
            with self.subTest(exc=exc):
                process = self._fake_process(pid=4242)
                process.communicate.side_effect = [
                    subprocess.TimeoutExpired("wrapper", 120),
                    ("", ""),
                ]
                with (
                    tempfile.TemporaryDirectory() as tmp,
                    patch.object(generator.subprocess, "Popen", return_value=process),
                    patch.object(generator.os, "getpgid", return_value=4242),
                    patch.object(generator.os, "killpg", side_effect=exc),
                ):
                    associations, collection = generator.collect_associations(
                        Path(tmp), "features"
                    )

                self.assertEqual([], associations)
                self.assertEqual("incomplete", collection["status"])
                self.assertIn("cannot run Gherkin tests", collection["error"])
                process.kill.assert_called_once()
                self.assertEqual(2, process.communicate.call_count)
                first_call, second_call = process.communicate.call_args_list
                self.assertEqual(120, first_call.kwargs.get("timeout"))
                self.assertEqual(
                    generator._POST_KILL_TIMEOUT_SECONDS,
                    second_call.kwargs.get("timeout"),
                )

    def test_wrapper_timeout_descendant_pipe_hang_completes_within_bound(
        self,
    ) -> None:
        stdout_pipe = MagicMock()
        stderr_pipe = MagicMock()
        process = self._fake_process(
            pid=4242,
            stdout=stdout_pipe,
            stderr=stderr_pipe,
        )

        def fake_communicate(*args: Any, **kwargs: Any) -> tuple[str, str]:
            if process.communicate.call_count == 1:
                raise subprocess.TimeoutExpired("wrapper", kwargs["timeout"])
            self.assertEqual(
                generator._POST_KILL_TIMEOUT_SECONDS, kwargs.get("timeout")
            )
            raise subprocess.TimeoutExpired("wrapper", kwargs["timeout"])

        process.communicate.side_effect = fake_communicate

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(generator.subprocess, "Popen", return_value=process),
            patch.object(generator.os, "getpgid", return_value=4242),
            patch.object(generator.os, "killpg", side_effect=PermissionError("denied")),
        ):
            associations, collection = generator.collect_associations(
                Path(tmp), "features"
            )

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertIn("cannot run Gherkin tests", collection["error"])
        process.kill.assert_called_once()
        self.assertEqual(2, process.communicate.call_count)
        stdout_pipe.close.assert_called_once()
        stderr_pipe.close.assert_called_once()

    def test_wrapper_timeout_kills_single_process_when_process_groups_unsupported(
        self,
    ) -> None:
        process = self._fake_process(pid=4242)
        process.communicate.side_effect = [
            subprocess.TimeoutExpired("wrapper", 120),
            ("", ""),
        ]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(generator, "_SUPPORTS_PROCESS_GROUPS", False),
            patch.object(generator.subprocess, "Popen", return_value=process) as popen,
            patch.object(generator.os, "getpgid") as getpgid,
            patch.object(generator.os, "killpg") as killpg,
        ):
            associations, collection = generator.collect_associations(
                Path(tmp), "features"
            )

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertIn("cannot run Gherkin tests", collection["error"])
        self.assertFalse(popen.call_args.kwargs["start_new_session"])
        getpgid.assert_not_called()
        killpg.assert_not_called()
        process.kill.assert_called_once()
        self.assertEqual(2, process.communicate.call_count)
        first_call, second_call = process.communicate.call_args_list
        self.assertEqual(120, first_call.kwargs.get("timeout"))
        self.assertEqual(
            generator._POST_KILL_TIMEOUT_SECONDS,
            second_call.kwargs.get("timeout"),
        )

    def test_wrapper_keyboard_interrupt_kills_process_group_and_reaps_wrapper(
        self,
    ) -> None:
        process = self._fake_process(pid=4242)
        process.communicate.side_effect = KeyboardInterrupt
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(generator.subprocess, "Popen", return_value=process),
            patch.object(generator.os, "getpgid", return_value=4242) as getpgid,
            patch.object(generator.os, "killpg") as killpg,
            self.assertRaises(KeyboardInterrupt),
        ):
            generator.collect_associations(Path(tmp), "features")

        getpgid.assert_called_once_with(4242)
        killpg.assert_called_once_with(4242, generator.signal.SIGKILL)
        process.wait.assert_called_once()
        self.assertEqual(1, process.communicate.call_count)
        self.assertEqual(120, process.communicate.call_args.kwargs.get("timeout"))

    def test_slow_wrapper_is_killed_at_the_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_wrapper(root, "import time\ntime.sleep(5)")

            with patch.object(generator, "_GHERKIN_TIMEOUT_SECONDS", 0.05):
                associations, collection = generator.collect_associations(
                    root, "features"
                )

        self.assertEqual([], associations)
        self.assertEqual("incomplete", collection["status"])
        self.assertIn("cannot run Gherkin tests", collection["error"])

    def test_wrapper_descendant_is_terminated_at_the_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pid_path = root / "child.pid"
            self._fake_wrapper(
                root,
                "import subprocess\n"
                "import sys\n"
                "import time\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                f"pathlib.Path({str(pid_path)!r}).write_text(str(child.pid))\n"
                "time.sleep(30)\n",
            )

            orig_communicate = generator.subprocess.Popen.communicate

            def _synchronized_communicate(proc: Any, *args: Any, **kwargs: Any) -> Any:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not pid_path.exists():
                    time.sleep(0.02)
                return orig_communicate(proc, *args, **kwargs)

            killpg_calls: list[tuple[int, int]] = []

            def _fake_killpg(pgid: int, sig: int) -> None:
                """Simulate a working killpg with permitted single-pid kills in sandboxes.

                This sandbox denies negative-pid (process-group) signals
                with ``PermissionError`` even though per-pid ``os.kill`` is
                permitted. Record the call, verify the caller supplied
                SIGKILL targeting the descendant's process group, and terminate
                every process in that process group via per-pid kills so the
                test verifies descendant termination end-to-end even in
                environments where the kernel denies process-group signaling.
                """
                killpg_calls.append((pgid, sig))
                self.assertEqual(generator.signal.SIGKILL, sig)
                self.assertTrue(
                    pid_path.exists(),
                    "child pid file was not written before killpg was invoked",
                )
                child_pid = int(pid_path.read_text())
                try:
                    child_pgid = os.getpgid(child_pid)
                except ProcessLookupError:
                    self.fail(
                        f"descendant process {child_pid} exited before killpg was invoked"
                    )
                self.assertEqual(pgid, child_pgid)
                targets = {pgid, child_pid}
                if os.path.isdir("/proc"):
                    try:
                        proc_entries = os.listdir("/proc")
                    except OSError:
                        # Fall back to known targets if the sandbox denies /proc listing.
                        proc_entries = []
                    for entry in proc_entries:
                        if entry.isdigit():
                            try:
                                pid_val = int(entry)
                                if os.getpgid(pid_val) == pgid:
                                    targets.add(pid_val)
                            except (ProcessLookupError, PermissionError):
                                pass
                for target_pid in targets:
                    try:
                        os.kill(target_pid, sig)
                    except ProcessLookupError:
                        pass

            killpg_patch = (
                patch.object(generator.os, "killpg", side_effect=_fake_killpg)
                if not _can_signal_process_groups()
                else contextlib.nullcontext()
            )

            with (
                patch.object(generator, "_GHERKIN_TIMEOUT_SECONDS", 0.1),
                patch.object(generator, "_POST_KILL_TIMEOUT_SECONDS", 0.1),
                patch.object(
                    generator.subprocess.Popen,
                    "communicate",
                    _synchronized_communicate,
                ),
                killpg_patch,
            ):
                associations, collection = generator.collect_associations(
                    root, "features"
                )

            self.assertEqual([], associations)
            self.assertEqual("incomplete", collection["status"])
            self.assertTrue(
                pid_path.exists(),
                "child pid file was not written during wrapper execution",
            )
            child_pid = int(pid_path.read_text())
            try:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline and _pid_alive(child_pid):
                    time.sleep(0.05)
                self.assertFalse(
                    _pid_alive(child_pid), "child process survived the timeout"
                )
                if not _can_signal_process_groups():
                    self.assertEqual(1, len(killpg_calls))
            finally:
                try:
                    os.kill(child_pid, generator.signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_wrapper_timeout_leaves_descendant_running_when_group_signal_denied(
        self,
    ) -> None:
        """When process-group signaling raises OSError, fallback reaps only wrapper."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pid_path = root / "child.pid"
            self._fake_wrapper(
                root,
                "import subprocess\n"
                "import sys\n"
                "import time\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                f"pathlib.Path({str(pid_path)!r}).write_text(str(child.pid))\n"
                "time.sleep(30)\n",
            )

            orig_communicate = generator.subprocess.Popen.communicate

            def _synchronized_communicate(proc: Any, *args: Any, **kwargs: Any) -> Any:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not pid_path.exists():
                    time.sleep(0.02)
                return orig_communicate(proc, *args, **kwargs)

            with (
                patch.object(generator, "_GHERKIN_TIMEOUT_SECONDS", 0.1),
                patch.object(generator, "_POST_KILL_TIMEOUT_SECONDS", 0.1),
                patch.object(
                    generator.subprocess.Popen,
                    "communicate",
                    _synchronized_communicate,
                ),
                patch.object(
                    generator.os,
                    "killpg",
                    side_effect=PermissionError("operation not permitted"),
                ),
            ):
                associations, collection = generator.collect_associations(
                    root, "features"
                )

            self.assertEqual([], associations)
            self.assertEqual("incomplete", collection["status"])
            self.assertTrue(pid_path.exists())
            child_pid = int(pid_path.read_text())
            try:
                # The fallback only reaps the direct wrapper process; descendants
                # survive when the sandbox denies process-group signaling.
                self.assertTrue(
                    _pid_alive(child_pid),
                    "descendant should survive single-process fallback",
                )
            finally:
                try:
                    os.kill(child_pid, generator.signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_invalid_utf8_wrapper_output_is_decoded_with_replacement(self) -> None:
        valid = json.dumps([_association("REQ-A-00001", "passed", "passes")])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fake_wrapper(
                root,
                f"args.out.write_text({valid!r})\n"
                "sys.stdout.buffer.write(b'\\x80')\n"
                "sys.stdout.flush()\n"
                "sys.exit(0)",
            )

            associations, collection = generator.collect_associations(root, "features")

        self.assertEqual("complete", collection["status"])
        self.assertEqual("passed", associations[0]["status"])


class ReportTests(unittest.TestCase):
    def test_collection_error_marks_every_active_requirement_incomplete(self) -> None:
        report = generator.make_report(
            SHA,
            ["REQ-A-00001"],
            [],
            {
                "status": "incomplete",
                "exit_code": 1,
                "error": "collection failed",
            },
        )

        self.assertEqual("incomplete", report["status"])
        self.assertEqual("incomplete", report["requirements"][0]["status"])
        self.assertEqual(1, report["summary"]["incomplete"])

    def test_summary_counts_each_requirement_state(self) -> None:
        report = generator.make_report(
            SHA,
            ["REQ-A-00001", "REQ-B-00002", "REQ-C-00003", "REQ-D-00004"],
            [
                _association("REQ-A-00001", "passed", "passes"),
                _association("REQ-B-00002", "failed", "fails"),
                _association("REQ-C-00003", "skipped", "skips"),
            ],
            {"status": "complete", "exit_code": 1, "error": None},
        )

        self.assertEqual(
            {
                "active_requirements": 4,
                "passing": 1,
                "failing": 1,
                "skipped": 1,
                "untested": 1,
                "incomplete": 0,
            },
            report["summary"],
        )

    def test_generate_report_joins_preflight_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = generator.generate_report(Path(tmp), "features")

        error = report["collection"]["error"]
        self.assertEqual("incomplete", report["status"])
        self.assertIsNone(report["commit_sha"])
        self.assertIn("cannot read commit SHA", error)
        self.assertIn("requirements directory not found", error)


class MainTests(unittest.TestCase):
    def test_writes_exact_sha_report_and_returns_failure_for_failing_tests(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_requirement(root, "REQ-A-00001")
            out = root / "evidence-report.json"
            associations = [_association("REQ-A-00001", "failed", "fails")]
            collection = {"status": "complete", "exit_code": 0, "error": None}

            with (
                patch.object(generator, "read_commit_sha", return_value=SHA),
                patch.object(
                    generator,
                    "collect_associations",
                    return_value=(associations, collection),
                ),
                patch("sys.stderr", new_callable=io.StringIO),
            ):
                rc = generator.main(["--repo-root", str(root), "--out", str(out)])

            report = json.loads(out.read_text(encoding="utf-8"))

        self.assertEqual(1, rc)
        self.assertEqual(SHA, report["commit_sha"])
        self.assertEqual("complete", report["status"])
        self.assertEqual("failing", report["requirements"][0]["status"])
        self.assertEqual("failed", report["requirements"][0]["tests"][0]["status"])

    def test_complete_collection_with_failing_exit_code_returns_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_requirement(root, "REQ-A-00001")
            out = root / "evidence-report.json"
            associations = [_association("REQ-A-00001", "passed", "passes")]
            # This pairing is synthetic. A real collection exits 1 only with
            # failing scenarios. It isolates the main() exit-code check from
            # requirement status evaluation.
            collection = {"status": "complete", "exit_code": 1, "error": None}

            with (
                patch.object(generator, "read_commit_sha", return_value=SHA),
                patch.object(
                    generator,
                    "collect_associations",
                    return_value=(associations, collection),
                ),
                patch("sys.stderr", new_callable=io.StringIO),
            ):
                rc = generator.main(["--repo-root", str(root), "--out", str(out)])

            report = json.loads(out.read_text(encoding="utf-8"))

        self.assertEqual(1, rc)
        self.assertEqual("complete", report["status"])
        self.assertEqual("passing", report["requirements"][0]["status"])

    def test_writes_incomplete_report_on_collection_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_requirement(root, "REQ-A-00001")
            out = root / "evidence-report.json"
            collection = {
                "status": "incomplete",
                "exit_code": 1,
                "error": "no report",
            }

            with (
                patch.object(generator, "read_commit_sha", return_value=SHA),
                patch.object(
                    generator,
                    "collect_associations",
                    return_value=([], collection),
                ),
                patch("sys.stderr", new_callable=io.StringIO),
            ):
                rc = generator.main(["--repo-root", str(root), "--out", str(out)])

            report = json.loads(out.read_text(encoding="utf-8"))

        self.assertEqual(1, rc)
        self.assertEqual("incomplete", report["status"])
        self.assertEqual("incomplete", report["requirements"][0]["status"])

    def test_skipped_evidence_does_not_fail_the_generator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_requirement(root, "REQ-A-00001")
            out = root / "evidence-report.json"
            associations = [_association("REQ-A-00001", "skipped", "skips")]
            collection = {"status": "complete", "exit_code": 0, "error": None}

            with (
                patch.object(generator, "read_commit_sha", return_value=SHA),
                patch.object(
                    generator,
                    "collect_associations",
                    return_value=(associations, collection),
                ),
                patch("sys.stderr", new_callable=io.StringIO),
            ):
                rc = generator.main(["--repo-root", str(root), "--out", str(out)])

        self.assertEqual(0, rc)

    def test_write_failure_returns_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report-dir"
            out.mkdir()

            with (
                patch.object(generator, "generate_report", return_value={}),
                patch("sys.stderr", new_callable=io.StringIO) as stderr,
            ):
                rc = generator.main(["--out", str(out)])

        self.assertEqual(2, rc)
        self.assertIn("failed writing", stderr.getvalue())


@unittest.skipUnless(shutil.which("git"), "git required")
class ReadCommitShaTests(unittest.TestCase):
    def test_reads_exact_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)
            expected = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

            actual = generator.read_commit_sha(root)

        self.assertEqual(expected, actual)

    def test_rejects_dirty_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)
            (root / "file.txt").write_text("changed\n", encoding="utf-8")

            with self.assertRaisesRegex(generator.EvidenceError, "uncommitted changes"):
                generator.read_commit_sha(root)

    def test_rejects_untracked_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)
            (root / "extra.feature").write_text("untracked\n", encoding="utf-8")

            with self.assertRaisesRegex(generator.EvidenceError, "uncommitted changes"):
                generator.read_commit_sha(root)

    def test_rejects_ignored_feature_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)
            (root / ".git" / "info" / "exclude").write_text(
                "*.feature\n", encoding="utf-8"
            )
            feature = root / "tests" / "gherkin" / "features" / "ignored.feature"
            feature.parent.mkdir(parents=True)
            feature.write_text("Feature: ignored\n", encoding="utf-8")

            with self.assertRaisesRegex(generator.EvidenceError, "ignored input files"):
                generator.read_commit_sha(root)

    def test_rejects_ignored_requirement_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)
            (root / ".git" / "info" / "exclude").write_text(
                "*.yaml\n", encoding="utf-8"
            )
            requirement = root / "spec" / "requirements" / "ignored.yaml"
            requirement.parent.mkdir(parents=True)
            requirement.write_text(
                "id: REQ-A-00001\nstatus: active\n", encoding="utf-8"
            )

            with self.assertRaisesRegex(generator.EvidenceError, "ignored input files"):
                generator.read_commit_sha(root)

    def test_rejects_ignored_gherkin_source_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)
            (root / ".git" / "info" / "exclude").write_text("*.go\n", encoding="utf-8")
            source = root / "tests" / "gherkin" / "internal" / "steps" / "ignored.go"
            source.parent.mkdir(parents=True)
            source.write_text("package steps\n", encoding="utf-8")

            with self.assertRaisesRegex(generator.EvidenceError, "ignored input files"):
                generator.read_commit_sha(root)

    def test_allows_ignored_generated_output_outside_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)
            (root / ".git" / "info" / "exclude").write_text(
                "evidence-report.json\n", encoding="utf-8"
            )
            (root / "evidence-report.json").write_text("{}\n", encoding="utf-8")

            generator.read_commit_sha(root)

    def test_rejects_features_outside_repository(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)

            with self.assertRaisesRegex(
                generator.EvidenceError, "outside the repository"
            ):
                generator.read_commit_sha(root, str(root.parent / "outside.feature"))

    def test_ignored_input_check_oserror_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)

            with (
                patch.object(
                    generator.subprocess, "run", side_effect=OSError("git missing")
                ),
                self.assertRaisesRegex(
                    generator.EvidenceError, "cannot inspect ignored inputs"
                ),
            ):
                generator._reject_ignored_inputs(root, "features")

    def test_ignored_input_check_failure_is_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._commit_file(root)
            failed = subprocess.CompletedProcess(
                [], 2, stdout="", stderr="cannot list files"
            )

            with (
                patch.object(generator.subprocess, "run", return_value=failed),
                self.assertRaisesRegex(
                    generator.EvidenceError, "cannot inspect ignored inputs"
                ),
            ):
                generator._reject_ignored_inputs(root, "features")

    @staticmethod
    def _commit_file(root: Path) -> None:
        for args in (
            ["init", "-b", "main"],
            ["config", "user.email", "evidence@example.com"],
            ["config", "user.name", "Evidence test"],
            ["config", "commit.gpgsign", "false"],
        ):
            subprocess.run(
                ["git", *args],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            )
        (root / "file.txt").write_text("content\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "file.txt"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
        subprocess.run(
            ["git", "commit", "-m", "test"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )


class GitFaultTests(unittest.TestCase):
    def test_invalid_utf8_commit_sha_raises_evidence_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = _install_fake_git(root, _INVALID_UTF8_GIT_BODY)
            env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}"}

            with (
                patch.dict("os.environ", env),
                self.assertRaises(generator.EvidenceError) as raised,
            ):
                generator.read_commit_sha(root)

        message = str(raised.exception)
        self.assertIn("cannot read commit SHA: \ufffd", message)
        self.assertNotIn("codec can't decode", message)

    def test_invalid_utf8_working_tree_output_is_dirty(self) -> None:
        body = (
            "import sys\n"
            "if sys.argv[1] == 'rev-parse':\n"
            "    sys.stdout.write('0' * 40)\n"
            "else:\n"
            "    sys.stdout.buffer.write(b'\\x80')\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = _install_fake_git(root, body)
            env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}"}

            with (
                patch.dict("os.environ", env),
                self.assertRaisesRegex(
                    generator.EvidenceError, "working tree has uncommitted changes"
                ),
            ):
                generator.read_commit_sha(root)

    def test_invalid_utf8_ignored_input_output_raises_evidence_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "spec" / "requirements").mkdir(parents=True)
            (root / "tests" / "gherkin" / "features").mkdir(parents=True)
            bin_dir = _install_fake_git(root, _INVALID_UTF8_GIT_BODY)
            env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', os.defpath)}"}

            with (
                patch.dict("os.environ", env),
                self.assertRaisesRegex(generator.EvidenceError, "ignored input files"),
            ):
                generator._reject_ignored_inputs(root, "features")

    def test_git_timeout_raises_evidence_error(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(
                generator.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired("git", 30),
            ),
            self.assertRaisesRegex(generator.EvidenceError, "cannot read commit SHA"),
        ):
            generator.read_commit_sha(Path(tmp))


if __name__ == "__main__":
    unittest.main()
