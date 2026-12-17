from __future__ import annotations

import ast
import contextlib
import inspect
import io
import itertools
import os
import re
import shlex
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
import warnings
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar
from unittest.mock import ANY, call, patch

import yaml

if __package__:
    from scripts import check_gate_invariant, ci
    from scripts import lint as checker
else:
    import check_gate_invariant
    import lint as checker

    import ci


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run a git command in *repo* and fail the test on a non-zero exit."""
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )


def _init_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "lint@example.com")
    _git(repo, "config", "user.name", "Lint Test")
    _git(repo, "config", "commit.gpgsign", "false")
    # A global commit-msg hook must not reject fixture commits when
    # test-lint-wrapper runs for an overlay-only change.
    no_hooks = repo / ".git" / "no-hooks"
    no_hooks.mkdir()
    _git(repo, "config", "core.hooksPath", str(no_hooks))


class HarnessOverlayTests(unittest.TestCase):
    """The Fullsend harness overlays carry no retired cache bootstrap.

    Issue #581 retires the bootstrap (ADR-0005 item 6): the overlays
    must not copy host files into the sandbox or pin
    ``PRE_COMMIT_HOME`` there. The ``pre_script`` slot itself stays
    free for the branch-sync pre-script (#549), so the guard rejects
    only the retired bootstrap artifacts, not any local pre-script.
    Like the workflow contract tests below, the check parses file
    text so it needs no PyYAML (the gate runs this file as a
    ``language: system`` hook). Only full-line comments are dropped,
    so a ``#`` inside a quoted scalar cannot hide a retired key;
    retired script and module names are matched as plain strings,
    and retired mapping keys are matched as a pattern that catches
    block and flow-mapping keys.
    """

    _OVERLAYS = (
        ".fullsend/harness/code.yaml",
        ".fullsend/harness/fix.yaml",
    )

    # Retired bootstrap artifacts: the two pre-script wrappers and
    # the cache builder they invoked. These names appear only as
    # script or module references, so they are matched as plain
    # strings.
    _RETIRED_SCRIPT_NAMES = (
        "pre-code-cache",
        "pre-fix-cache",
        "pre_commit_cache",
        "pre-commit-cache",
    )

    # The overlay mapping keys that seeded the sandbox with host
    # files or a pinned PRE_COMMIT_HOME. A key counts only in a
    # mapping-key position: at the start of a line (optionally
    # after a sequence dash), or directly after a flow-sequence,
    # flow-mapping, or comma opener. Scalar values that name a
    # retired key ('echo "host_files: old"') and names glued into
    # a longer one (check-host_files.sh) hold no such position, so
    # they do not match.
    _RETIRED_KEY_PATTERN = re.compile(
        r"""(?m)(?:^\s*(?:-\s+)?|(?<=[\[{,]))"""
        r"""\s*["']?(?:host_files|PRE_COMMIT_HOME)["']?\s*:"""
    )

    @classmethod
    def _overlay_violations(cls) -> dict[str, list[str]]:
        """Return every retired-bootstrap violation of every overlay.

        The result maps an overlay that holds violations to its list
        of violations, so a clean overlay has no entry. The overlays
        are read through ``checker.REPO_ROOT`` so the fixture tests
        can point the same guard at temporary overlays.
        """
        violations: dict[str, list[str]] = {}
        for name in cls._OVERLAYS:
            text = (checker.REPO_ROOT / name).read_text(encoding="utf-8")
            # Drop full-line comments only: a "#" inside a quoted
            # scalar ("#status") is data, so cutting a line at
            # its first "#" could hide a retired key.
            uncommented = "\n".join(
                line for line in text.splitlines() if not line.lstrip().startswith("#")
            )
            found = [
                f"retired script reference: {script}"
                for script in cls._RETIRED_SCRIPT_NAMES
                if script in uncommented
            ]
            key = cls._RETIRED_KEY_PATTERN.search(uncommented)
            if key is not None:
                found.append(f"retired mapping key: {key.group(0).strip()!r}")
            if found:
                violations[name] = found
        return violations

    def test_retired_key_pattern_matches_only_mapping_keys(self) -> None:
        # A retired key counts only in a mapping-key position: a
        # block key (alone or after a sequence dash) or a flow key
        # (after "{", "[", or ","). Scalar values that name the key
        # and names glued into a longer one must not match.
        for text, matches in (
            ("PRE_COMMIT_HOME: /x", True),
            ("host_files:", True),
            ("  - host_files: []", True),
            ('sandbox: {"PRE_COMMIT_HOME": "/x"}', True),
            ("{host_files: []}", True),
            ("pre_script: 'echo \"host_files: old\"'", False),
            ("pre_script: scripts/check-host_files.sh", False),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    matches, self._RETIRED_KEY_PATTERN.search(text) is not None
                )

    def test_overlays_carry_no_retired_cache_bootstrap(self) -> None:
        self.assertEqual({}, self._overlay_violations())


class HarnessOverlayGuardFixtureTests(unittest.TestCase):
    """The overlay guard gives the correct verdict on fixture overlays.

    ``HarnessOverlayTests`` proves that the shipped overlays are
    clean. These cases prove the guard logic itself: each case
    writes both overlays under a temporary ``checker.REPO_ROOT``
    and runs the same guard, so the fixture exercises the real
    code path — overlay discovery, comment handling, retired
    script names, and the mapping-key pattern — not a copy of it.
    """

    def _guard_violations(self, code: str, fix: str) -> dict[str, list[str]]:
        """Write both fixture overlays and run the real guard on them."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        root = Path(temporary_directory.name).resolve()
        harness = root / ".fullsend" / "harness"
        harness.mkdir(parents=True)
        (harness / "code.yaml").write_text(code, encoding="utf-8")
        (harness / "fix.yaml").write_text(fix, encoding="utf-8")
        with patch.object(checker, "REPO_ROOT", root):
            return HarnessOverlayTests._overlay_violations()

    def test_guard_verdicts_on_fixture_overlays(self) -> None:
        # A legitimate overlay: a base pin, a local pre-script, and
        # scalar text that names a retired key without mapping it.
        clean = (
            'base: "https://example.invalid/harness/code.yaml"\n'
            "pre_script: scripts/pre-fix.sh\n"
            "post_script: 'echo \"host_files: old\"'\n"
            "env:\n"
            "    sandbox:\n"
            '        TIMEOUT_SECONDS: "2700"\n'
        )
        # The retired forms: a nested block key, a flow-mapping key,
        # a retired pre-script reference, and a full-line comment.
        block_key = clean + "        PRE_COMMIT_HOME: /opt/cache\n"
        flow_key = clean + '        CACHE: {"PRE_COMMIT_HOME": "/opt/cache"}\n'
        retired_script = clean.replace(
            "pre_script: scripts/pre-fix.sh",
            "pre_script: scripts/pre-fix-cache.sh",
        )
        comment = clean + "# PRE_COMMIT_HOME is no longer pinned here.\n"
        # Each expectation pairs an overlay that must be reported
        # with the retired artifact its violation must name.
        for case, code, fix, expected in (
            ("legitimate content passes", clean, clean, ()),
            (
                "a block retired key in code.yaml fails",
                block_key,
                clean,
                ((".fullsend/harness/code.yaml", "PRE_COMMIT_HOME"),),
            ),
            (
                "a flow retired key in fix.yaml fails",
                clean,
                flow_key,
                ((".fullsend/harness/fix.yaml", "PRE_COMMIT_HOME"),),
            ),
            (
                "a retired script reference fails",
                retired_script,
                clean,
                ((".fullsend/harness/code.yaml", "pre-fix-cache"),),
            ),
            (
                "a full-line comment naming PRE_COMMIT_HOME passes",
                comment,
                comment,
                (),
            ),
        ):
            with self.subTest(case=case):
                violations = self._guard_violations(code, fix)
                self.assertEqual(
                    [overlay for overlay, _ in expected], sorted(violations)
                )
                for overlay, token in expected:
                    self.assertIn(token, " ".join(violations[overlay]))


class AsListTests(unittest.TestCase):
    def test_empty_or_non_list_returns_empty_list(self) -> None:
        self.assertEqual([], checker._as_list(None))
        self.assertEqual([], checker._as_list("string"))
        self.assertEqual([], checker._as_list(123))
        self.assertEqual([], checker._as_list({}))

    def test_filters_non_mapping_elements(self) -> None:
        items = [None, "scalar", 42, {"repo": "local"}, [], None, {"id": "x"}]
        self.assertEqual([{"repo": "local"}, {"id": "x"}], checker._as_list(items))


class AnyAlwaysRunTests(unittest.TestCase):
    def test_true_when_a_hook_declares_always_run(self) -> None:
        config = {
            "repos": [{"repo": "local", "hooks": [{"id": "a", "always_run": True}]}]
        }
        self.assertTrue(checker._any_always_run(config))

    def test_false_when_no_hook_declares_it(self) -> None:
        config = {"repos": [{"repo": "local", "hooks": [{"id": "x"}]}]}
        self.assertFalse(checker._any_always_run(config))

    def test_handles_null_and_malformed_repos_and_hooks(self) -> None:
        configs = [
            {"repos": None},
            {"repos": [None]},
            {"repos": ["scalar"]},
            {"repos": [{"repo": "local", "hooks": None}]},
            {"repos": [{"repo": "local", "hooks": [None]}]},
            {"repos": [{"repo": "local", "hooks": ["scalar"]}]},
        ]
        for config in configs:
            with self.subTest(config=config):
                self.assertFalse(checker._any_always_run(config))

    def test_finds_always_run_despite_malformed_entries(self) -> None:
        config = {
            "repos": [
                None,
                "not-a-dict",
                {
                    "repo": "local",
                    "hooks": [
                        None,
                        "not-a-hook",
                        {"id": "a", "always_run": True},
                    ],
                },
            ]
        }
        self.assertTrue(checker._any_always_run(config))


class HookTriggersTests(unittest.TestCase):
    def test_handles_null_and_malformed_repos_and_hooks(self) -> None:
        configs = [
            {"repos": None},
            {"repos": [None]},
            {"repos": ["scalar"]},
            {"repos": [{"repo": "local", "hooks": None}]},
            {"repos": [{"repo": "local", "hooks": [None]}]},
            {"repos": [{"repo": "local", "hooks": ["scalar"]}]},
        ]
        for config in configs:
            with self.subTest(config=config):
                self.assertEqual({}, checker._hook_triggers(config))

    def test_extracts_triggers_despite_malformed_entries(self) -> None:
        config = {
            "repos": [
                None,
                "not-a-dict",
                {
                    "repo": "local",
                    "hooks": [
                        None,
                        "not-a-hook",
                        {"id": "my-hook", "files": r"\.py$"},
                    ],
                },
            ]
        }
        triggers = checker._hook_triggers(config)
        self.assertIn("my-hook", triggers)
        self.assertEqual(r"\.py$", triggers["my-hook"].files)


class ExistingConfigPathsTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name).resolve()

    def test_returns_the_existing_configurations_gate_first(self) -> None:
        gate = self.root / "gate.yaml"
        ci = self.root / "ci.yaml"
        absent_gate = self.root / "absent-gate.yaml"
        absent_ci = self.root / "absent-ci.yaml"
        gate.write_text("repos: []\n", encoding="utf-8")
        ci.write_text("repos: []\n", encoding="utf-8")
        for case, gate_path, ci_path, expected in (
            ("both present", gate, ci, [gate, ci]),
            ("merge skew: only the gate", gate, absent_ci, [gate]),
            ("none present", absent_gate, absent_ci, []),
        ):
            with (
                self.subTest(case=case),
                patch.object(checker, "CONFIG_PATH", gate_path),
                patch.object(checker, "CI_CONFIG_PATH", ci_path),
            ):
                self.assertEqual(expected, checker._existing_config_paths())

    def test_gate_only_omits_the_ci_configuration_even_when_present(self) -> None:
        gate = self.root / "gate.yaml"
        ci = self.root / "ci.yaml"
        gate.write_text("repos: []\n", encoding="utf-8")
        ci.write_text("repos: []\n", encoding="utf-8")
        with (
            patch.object(checker, "CONFIG_PATH", gate),
            patch.object(checker, "CI_CONFIG_PATH", ci),
        ):
            self.assertEqual([gate], checker._existing_config_paths(gate_only=True))


class ChangedFilesTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name).resolve()
        _init_repo(self.root)
        (self.root / "committed.txt").write_text("one\n", encoding="utf-8")
        _git(self.root, "add", "committed.txt")
        _git(
            self.root,
            "-c",
            f"core.hooksPath={self.root / '.git' / 'no-hooks'}",
            "commit",
            "-m",
            "initial",
        )

    def test_includes_unstaged_edits(self) -> None:
        (self.root / "committed.txt").write_text("two\n", encoding="utf-8")
        with patch.object(checker, "REPO_ROOT", self.root):
            self.assertEqual(["committed.txt"], checker._changed_files())

    def test_includes_staged_additions(self) -> None:
        (self.root / "new.txt").write_text("new\n", encoding="utf-8")
        _git(self.root, "add", "new.txt")
        with patch.object(checker, "REPO_ROOT", self.root):
            self.assertEqual(["new.txt"], checker._changed_files())

    def test_excludes_deleted_paths(self) -> None:
        (self.root / "committed.txt").unlink()
        with patch.object(checker, "REPO_ROOT", self.root):
            self.assertEqual([], checker._changed_files())

    def test_no_changes_returns_empty_list(self) -> None:
        with patch.object(checker, "REPO_ROOT", self.root):
            self.assertEqual([], checker._changed_files())


class GateOnlyHelpTextTests(unittest.TestCase):
    def test_gate_only_help_uses_canonical_ci_configuration_term(self) -> None:
        """The --gate-only help text reuses canonical sibling terminology."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit):
            checker.main(["--help"])
        normalized = " ".join(buf.getvalue().split())
        self.assertIn("the CI configuration (.github/pre-commit-ci.yaml)", normalized)
        self.assertNotIn("CI-only configurations", normalized)


class MainCliMappingTests(unittest.TestCase):
    """``main()`` translates flags into ``pre-commit run`` invocations.

    ``_existing_config_paths`` is pinned to both configurations so the
    cases stay deterministic on merge-skew trees where
    ``.github/pre-commit-ci.yaml`` does not exist yet.
    """

    def setUp(self) -> None:
        # Both configurations exist. Only bare mode reads them, for
        # the always_run decision.
        self.gate_config = {"repos": [{"repo": "local", "hooks": [{"id": "x"}]}]}
        self.ci_config = {"repos": [{"repo": "local", "hooks": [{"id": "y"}]}]}
        paths_patcher = patch.object(
            checker,
            "_existing_config_paths",
            return_value=[checker.CONFIG_PATH, checker.CI_CONFIG_PATH],
        )
        paths_patcher.start()
        self.addCleanup(paths_patcher.stop)
        config_patcher = patch.object(
            checker,
            "_load_config",
            side_effect=self._config_for_path,
        )
        self.load_config_mock = config_patcher.start()
        self.addCleanup(config_patcher.stop)

    def _config_for_path(self, path: Path) -> dict[str, object]:
        if path == checker.CONFIG_PATH:
            return self.gate_config
        return self.ci_config

    def _expected_run_calls(
        self, scope_args: list[str], paths: tuple[Path, ...] | None = None
    ) -> list:
        configurations = paths or (checker.CONFIG_PATH, checker.CI_CONFIG_PATH)
        return [
            call(
                ["pre-commit", "run", "--config", str(path), *scope_args],
                cwd=str(checker.REPO_ROOT),
                check=False,
                stdout=ANY,
                env=ANY,
            )
            for path in configurations
        ]

    def test_all_files_maps_to_pre_commit_all_files(self) -> None:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            rc = checker.main(["--all-files"])
        self.assertEqual(
            self._expected_run_calls(["--all-files"]), mock_run.call_args_list
        )
        self.assertEqual(0, rc)

    def test_files_maps_to_pre_commit_files(self) -> None:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            rc = checker.main(["--files", "a.py", "b.yaml"])
        self.assertEqual(
            self._expected_run_calls(["--files", "a.py", "b.yaml"]),
            mock_run.call_args_list,
        )
        self.assertEqual(0, rc)

    def test_bare_mode_maps_to_changed_files(self) -> None:
        with (
            patch.object(checker, "_changed_files", return_value=["x.py"]),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            rc = checker.main([])
        self.assertEqual(
            self._expected_run_calls(["--files", "x.py"]), mock_run.call_args_list
        )
        self.assertEqual(0, rc)

    def test_bare_mode_with_no_changes_and_no_always_run_skips_pre_commit(
        self,
    ) -> None:
        with (
            patch.object(checker, "_changed_files", return_value=[]),
            patch("subprocess.run") as mock_run,
        ):
            rc = checker.main([])
        mock_run.assert_not_called()
        self.assertEqual(0, rc)

    def test_bare_mode_with_no_changes_but_always_run_hook_still_runs(self) -> None:
        # An always_run hook in the gate keeps every configuration
        # running with --files and no file arguments.
        self.gate_config = {
            "repos": [{"repo": "local", "hooks": [{"id": "a", "always_run": True}]}]
        }
        with (
            patch.object(checker, "_changed_files", return_value=[]),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            rc = checker.main([])
        self.assertEqual(self._expected_run_calls(["--files"]), mock_run.call_args_list)
        self.assertEqual(0, rc)

    def test_bare_mode_with_no_changes_but_ci_always_run_hook_still_runs(self) -> None:
        # An always_run hook in ANY configuration is enough: bare mode
        # must not print "No files to check." while the CI
        # configuration still has work to do.
        self.ci_config = {
            "repos": [{"repo": "local", "hooks": [{"id": "a", "always_run": True}]}]
        }
        with (
            patch.object(checker, "_changed_files", return_value=[]),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            rc = checker.main([])
        self.assertEqual(self._expected_run_calls(["--files"]), mock_run.call_args_list)
        self.assertEqual(0, rc)

    def test_missing_ci_config_runs_only_the_gate_configuration(self) -> None:
        # Merge skew: a branch that predates the cutover has no
        # .github/pre-commit-ci.yaml, so only the gate configuration
        # runs, and --all-files reads no configuration.
        with (
            patch.object(
                checker, "_existing_config_paths", return_value=[checker.CONFIG_PATH]
            ),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            rc = checker.main(["--all-files"])
        self.assertEqual(
            self._expected_run_calls(["--all-files"], (checker.CONFIG_PATH,)),
            mock_run.call_args_list,
        )
        self.assertEqual([], self.load_config_mock.call_args_list)
        self.assertEqual(0, rc)

    def _gate_only_aware_paths(self, *, gate_only: bool = False) -> list[Path]:
        """Mirror ``_existing_config_paths``'s ``gate_only`` branch.

        The suite-wide ``_existing_config_paths`` patch returns a fixed
        value regardless of arguments, so a ``--gate-only`` test
        installs this honoring side effect instead.
        """
        if gate_only:
            return [checker.CONFIG_PATH]
        return [checker.CONFIG_PATH, checker.CI_CONFIG_PATH]

    def test_gate_only_runs_only_the_gate_configuration(self) -> None:
        # --gate-only skips the CI configuration, matching the offline
        # sandbox scope (issue #1116).
        with (
            patch.object(
                checker,
                "_existing_config_paths",
                side_effect=self._gate_only_aware_paths,
            ),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            rc = checker.main(["--gate-only", "--all-files"])
        self.assertEqual(
            self._expected_run_calls(["--all-files"], (checker.CONFIG_PATH,)),
            mock_run.call_args_list,
        )
        self.assertEqual(0, rc)

    def test_gate_only_bare_mode_checks_only_the_gate_for_always_run(self) -> None:
        # Bare mode with no changed files only keeps running when some
        # configuration has an always_run hook; --gate-only must base
        # that decision on the gate configuration alone, ignoring an
        # always_run hook that exists only in the CI configuration.
        self.ci_config = {
            "repos": [{"repo": "local", "hooks": [{"id": "a", "always_run": True}]}]
        }
        with (
            patch.object(
                checker,
                "_existing_config_paths",
                side_effect=self._gate_only_aware_paths,
            ),
            patch.object(checker, "_changed_files", return_value=[]),
            patch("subprocess.run") as mock_run,
        ):
            rc = checker.main(["--gate-only"])
        mock_run.assert_not_called()
        self.assertEqual(0, rc)

    def test_missing_gate_config_is_an_error(self) -> None:
        # The gate configuration is required; unlike a missing CI
        # configuration it is not merge skew.
        with tempfile.TemporaryDirectory() as directory:
            absent_gate = Path(directory) / "absent-gate.yaml"
            with (
                patch.object(checker, "CONFIG_PATH", absent_gate),
                patch("subprocess.run") as mock_run,
            ):
                buf = io.StringIO()
                with contextlib.redirect_stderr(buf):
                    rc = checker.main(["--all-files"])
        self.assertEqual(1, rc)
        mock_run.assert_not_called()
        self.assertIn(str(absent_gate), buf.getvalue())

    def test_every_configuration_runs_when_the_first_fails(self) -> None:
        for return_codes, expected in (
            ([1, 2], 1),  # both fail: the FIRST non-zero code wins
            ([0, 3], 3),  # only the CI configuration fails: it propagates
        ):
            with self.subTest(return_codes=return_codes):
                with patch("subprocess.run") as mock_run:
                    mock_run.side_effect = [
                        subprocess.CompletedProcess(args=[], returncode=code)
                        for code in return_codes
                    ]
                    rc = checker.main(["--all-files"])
                self.assertEqual(2, mock_run.call_count)
                self.assertEqual(expected, rc)

    def test_failing_configurations_are_named(self) -> None:
        # The exit code alone cannot say which configuration failed;
        # one stderr line names every failing configuration, and a
        # fully passing run prints no such line.
        for return_codes, expected_line in (
            (
                [0, 3],
                "ERROR: these configurations failed: .github/pre-commit-ci.yaml",
            ),
            (
                [1, 2],
                (
                    "ERROR: these configurations failed: .pre-commit-config.yaml, "
                    ".github/pre-commit-ci.yaml"
                ),
            ),
        ):
            with self.subTest(return_codes=return_codes):
                with patch("subprocess.run") as mock_run:
                    mock_run.side_effect = [
                        subprocess.CompletedProcess(args=[], returncode=code)
                        for code in return_codes
                    ]
                    buf = io.StringIO()
                    with contextlib.redirect_stderr(buf):
                        checker.main(["--all-files"])
                self.assertIn(expected_line, buf.getvalue())
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--all-files"])
        self.assertEqual(0, rc)
        self.assertNotIn("these configurations failed", buf.getvalue())

    def test_missing_pre_commit_binary_fails_with_the_pinned_version(self) -> None:
        # A missing pre-commit binary must not raise a traceback. Both
        # configurations are attempted, one clear error names the
        # pinned version, and the summary names both configurations.
        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = FileNotFoundError("pre-commit")
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--all-files"])
        self.assertEqual(1, rc)
        self.assertEqual(2, mock_run.call_count)
        message = buf.getvalue()
        self.assertIn("cannot run pre-commit", message)
        self.assertEqual(1, message.count("cannot run pre-commit"))
        self.assertIn(checker.PRE_COMMIT_VERSION, message)
        self.assertIn("--print-pre-commit-version", message)
        self.assertIn(
            "ERROR: these configurations failed: .pre-commit-config.yaml, "
            ".github/pre-commit-ci.yaml",
            message,
        )

    def test_launch_failure_still_runs_the_remaining_configurations(self) -> None:
        # The gate configuration cannot launch; the CI configuration
        # must still be attempted, and the summary must name only the
        # gate.
        with patch.object(
            checker, "_run_pre_commit", side_effect=[None, 0]
        ) as mock_run_pre_commit:
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--all-files"])
        self.assertEqual(
            [
                [
                    "pre-commit",
                    "run",
                    "--config",
                    str(checker.CONFIG_PATH),
                    "--all-files",
                ],
                [
                    "pre-commit",
                    "run",
                    "--config",
                    str(checker.CI_CONFIG_PATH),
                    "--all-files",
                ],
            ],
            [c.args[0] for c in mock_run_pre_commit.call_args_list],
        )
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn(
            "ERROR: these configurations failed: .pre-commit-config.yaml", message
        )
        self.assertNotIn(".github/pre-commit-ci.yaml", message)

    def test_launch_failure_of_every_configuration_names_both(self) -> None:
        # Both configurations cannot launch: one clear error (not one
        # per configuration), the summary names both, and the return
        # value is 1.
        with patch.object(
            checker, "_run_pre_commit", return_value=None
        ) as mock_run_pre_commit:
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--all-files"])
        self.assertEqual(2, mock_run_pre_commit.call_count)
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn(
            "ERROR: these configurations failed: .pre-commit-config.yaml, "
            ".github/pre-commit-ci.yaml",
            message,
        )
        self.assertEqual(1, message.count("cannot run pre-commit"))


class MainEnvironmentTests(unittest.TestCase):
    def test_offline_run_sets_the_zizmor_flag(self) -> None:
        with (
            patch.dict(os.environ, ci.clean_env(), clear=True),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            checker.main(["--all-files"])
            self.assertEqual("true", os.environ.get("ZIZMOR_NO_ONLINE_AUDITS"))

    def test_offline_preserves_a_caller_pre_commit_home(self) -> None:
        # The cache bootstrap is retired (#581): an offline run must
        # leave a caller-set PRE_COMMIT_HOME alone.
        sentinel = "/tmp/opencode/sentinel-pre-commit-home"
        with (
            patch.dict(os.environ, ci.clean_env(), clear=True),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            os.environ["PRE_COMMIT_HOME"] = sentinel
            checker.main(["--all-files"])
            self.assertEqual(sentinel, os.environ.get("PRE_COMMIT_HOME"))

    def test_offline_leaves_an_unset_pre_commit_home_unset(self) -> None:
        # The mirror of the case above: no caller value means the
        # wrapper must not create one.
        with (
            patch.dict(os.environ, ci.clean_env(), clear=True),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            checker.main(["--all-files"])
            self.assertNotIn("PRE_COMMIT_HOME", os.environ)

    def test_online_does_not_force_zizmor_offline(self) -> None:
        with (
            patch.dict(os.environ, ci.clean_env(), clear=True),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            checker.main(["--all-files", "--online"])
            self.assertNotIn("ZIZMOR_NO_ONLINE_AUDITS", os.environ)

    def test_zizmor_flag_is_not_overridden_when_caller_set_it(self) -> None:
        with (
            patch.dict(os.environ, ci.clean_env(), clear=True),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            os.environ["ZIZMOR_NO_ONLINE_AUDITS"] = "false"
            checker.main(["--all-files"])
            self.assertEqual("false", os.environ.get("ZIZMOR_NO_ONLINE_AUDITS"))


class MainCheckParityTests(unittest.TestCase):
    def setUp(self) -> None:
        # Both configurations exist, so the cases stay deterministic on
        # merge-skew trees where .github/pre-commit-ci.yaml does not
        # exist yet.
        paths_patcher = patch.object(
            checker,
            "_existing_config_paths",
            return_value=[checker.CONFIG_PATH, checker.CI_CONFIG_PATH],
        )
        paths_patcher.start()
        self.addCleanup(paths_patcher.stop)
        # Trigger comparison is not most of these tests' focus: both
        # configurations load empty by default, so no hook ID is ever
        # shared and nothing can mismatch. Tests exercising the trigger
        # comparison itself override this with their own patch.
        load_patcher = patch.object(checker, "_load_config", return_value={})
        load_patcher.start()
        self.addCleanup(load_patcher.stop)

    def _validate_call(self, path: Path) -> call:
        return call(
            ["pre-commit", "validate-config", str(path)],
            cwd=str(checker.REPO_ROOT),
            check=False,
        )

    def _config(self, hooks: dict[str, dict[str, object]]) -> dict[str, object]:
        """Build a minimal one-repo configuration from ``id -> {trigger: value}``."""
        return {
            "repos": [
                {
                    "repo": "local",
                    "hooks": [
                        {"id": hook_id, **fields} for hook_id, fields in hooks.items()
                    ],
                }
            ]
        }

    _PARITY_SUCCESS_LINE = (
        "PARITY CHECK PASSED: .pre-commit-config.yaml, "
        ".github/pre-commit-ci.yaml valid.\n"
    )

    def test_check_parity_validates_each_configuration_then_reads_both(
        self,
    ) -> None:
        # --check-parity validates the configurations through
        # pre-commit first; once both validate, it loads each
        # configuration (_load_each_config) to compare shared hooks'
        # files/exclude triggers.
        with (
            patch.object(checker, "_load_config", return_value={}) as mock_load,
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(
            [
                self._validate_call(checker.CONFIG_PATH),
                self._validate_call(checker.CI_CONFIG_PATH),
            ],
            mock_run.call_args_list,
        )
        self.assertEqual(
            [call(checker.CONFIG_PATH), call(checker.CI_CONFIG_PATH)],
            mock_load.call_args_list,
        )
        # The success line names both configuration paths, claims
        # validity alone, and makes no cache claim.
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_validate_config_failure_skips_trigger_comparison(self) -> None:
        # A configuration that fails pre-commit's own validation never
        # reaches trigger comparison; there is no point parsing a
        # configuration pre-commit itself rejects.
        with (
            patch.object(checker, "_load_config") as mock_load,
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=1)
            rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        mock_load.assert_not_called()

    def test_online_does_not_change_the_parity_output(self) -> None:
        # --online allows network access and zizmor's online audits;
        # it must not change --check-parity's output.
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity", "--online"])
        self.assertEqual(0, rc)
        self.assertEqual(
            [
                self._validate_call(checker.CONFIG_PATH),
                self._validate_call(checker.CI_CONFIG_PATH),
            ],
            mock_run.call_args_list,
        )
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_detects_hook_files_mismatch(self) -> None:
        # A shared hook's files: pattern diverges between the gate and
        # CI configurations: parity fails and the mismatch is named.
        gate_config = self._config({"my-hook": {"files": r"\.py$"}})
        ci_config = self._config({"my-hook": {"files": r"\.go$"}})

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("'my-hook'", message)
        self.assertIn("files mismatch", message)
        self.assertIn(r"\.py$", message)
        self.assertIn(r"\.go$", message)

    def test_check_parity_detects_hook_exclude_mismatch(self) -> None:
        # A shared hook's exclude: pattern diverges between the gate
        # and CI configurations: parity fails and the mismatch is
        # named.
        gate_config = self._config({"my-hook": {"exclude": r"^vendor/"}})
        ci_config = self._config({"my-hook": {"exclude": r"^third_party/"}})

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("'my-hook'", message)
        self.assertIn("exclude mismatch", message)
        self.assertIn("^vendor/", message)
        self.assertIn("^third_party/", message)

    def test_check_parity_passes_with_identical_triggers(self) -> None:
        # Identical files/exclude triggers for a shared hook, and a
        # hook present in only one configuration, both pass cleanly.
        gate_config = self._config(
            {
                "shared-hook": {"files": r"\.py$", "exclude": r"^vendor/"},
                "gate-only-hook": {"files": r"\.sh$"},
            }
        )
        ci_config = self._config(
            {
                "shared-hook": {"files": r"\.py$", "exclude": r"^vendor/"},
                "ci-only-hook": {"files": r"\.go$"},
            }
        )

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_treats_an_omitted_files_trigger_as_empty(self) -> None:
        # An omitted files: key and an explicit empty string are
        # pre-commit-equivalent (match everything); they must not be
        # reported as a mismatch. (exclude is not pre-commit-equivalent
        # between omitted and explicit empty -- see
        # test_check_parity_detects_omitted_vs_explicit_empty_exclude.)
        gate_config = self._config({"shared-hook": {}})
        ci_config = self._config({"shared-hook": {"files": ""}})

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_detects_omitted_vs_explicit_empty_exclude(self) -> None:
        # An omitted exclude pattern defaults to r"^$" in pre-commit,
        # whereas an explicit exclude: "" matches all paths. The
        # parity check must detect this divergence rather than
        # collapsing both to the empty string.
        gate_config = self._config({"shared-hook": {}})
        ci_config = self._config({"shared-hook": {"exclude": ""}})

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("hook 'shared-hook' exclude mismatch", message)

    def test_check_parity_detects_hook_trigger_attribute_mismatch(self) -> None:
        # Divergence in any execution filter attribute -- not just
        # files/exclude -- must fail parity (#849): types, types_or,
        # exclude_types, always_run, and stages are all compared.
        test_cases: list[tuple[str, dict[str, object], dict[str, object]]] = [
            ("always_run", {"always_run": True}, {}),
            ("types", {"types": ["python"]}, {"types": ["yaml"]}),
            ("types_or", {"types_or": ["python"]}, {}),
            ("exclude_types", {"exclude_types": ["json"]}, {}),
            ("stages", {"stages": ["pre-commit"]}, {"stages": ["pre-push"]}),
        ]
        for field, gate_attrs, ci_attrs in test_cases:
            with self.subTest(field=field):
                gate_config = self._config({"shared-hook": gate_attrs})
                ci_config = self._config({"shared-hook": ci_attrs})

                def _config_for_path(
                    path: Path,
                    gate_config: dict[str, object] = gate_config,
                    ci_config: dict[str, object] = ci_config,
                ) -> dict[str, object]:
                    return gate_config if path == checker.CONFIG_PATH else ci_config

                with (
                    patch.object(checker, "_load_config", side_effect=_config_for_path),
                    patch("subprocess.run") as mock_run,
                ):
                    mock_run.return_value = subprocess.CompletedProcess(
                        args=[], returncode=0
                    )
                    buf = io.StringIO()
                    with contextlib.redirect_stderr(buf):
                        rc = checker.main(["--check-parity"])
                self.assertEqual(1, rc)
                message = buf.getvalue()
                self.assertIn("PARITY CHECK FAILED", message)
                self.assertIn(f"hook 'shared-hook' {field} mismatch", message)

    def test_check_parity_passes_with_identical_execution_filter_attributes(
        self,
    ) -> None:
        # Identical types/types_or/exclude_types/always_run/stages
        # pass cleanly, including when list order differs: comparison
        # sorts before comparing.
        gate_config = self._config(
            {
                "shared-hook": {
                    "types": ["python", "text"],
                    "types_or": ["yaml", "json"],
                    "exclude_types": ["binary"],
                    "always_run": True,
                    "stages": ["pre-push", "pre-commit"],
                }
            }
        )
        ci_config = self._config(
            {
                "shared-hook": {
                    "types": ["text", "python"],
                    "types_or": ["json", "yaml"],
                    "exclude_types": ["binary"],
                    "always_run": True,
                    "stages": ["pre-commit", "pre-push"],
                }
            }
        )

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_treats_omitted_types_as_pre_commit_default(self) -> None:
        # An omitted types: key and pre-commit's own default, [file],
        # are equivalent; they must not be reported as a mismatch.
        gate_config = self._config({"shared-hook": {}})
        ci_config = self._config({"shared-hook": {"types": ["file"]}})

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_detects_default_stages_mismatch_on_inherited_hooks(
        self,
    ) -> None:
        # A shared hook that omits stages: inherits the configuration's
        # top-level default_stages (#868); when the two configurations
        # set different top-level default_stages, the inherited stages
        # diverge even though neither hook names stages explicitly.
        gate_config = self._config({"shared-hook": {}})
        gate_config["default_stages"] = ["pre-commit"]
        ci_config = self._config({"shared-hook": {}})
        ci_config["default_stages"] = ["pre-push"]

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("hook 'shared-hook' stages mismatch", message)

    def test_check_parity_inherits_default_stages_on_explicit_empty_stages(
        self,
    ) -> None:
        # An explicit stages: [] inherits the configuration's top-level
        # default_stages just like an omitted stages key does
        # (pre-commit's hook.stages or config.default_stages rule);
        # the two must not be treated as a mismatch.
        gate_config = self._config({"shared-hook": {"stages": []}})
        gate_config["default_stages"] = ["pre-commit"]
        ci_config = self._config({"shared-hook": {}})
        ci_config["default_stages"] = ["pre-commit"]

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_inherits_default_stages_with_omitted_stages_first_and_explicit_empty_second(
        self,
    ) -> None:
        # Symmetrically to explicit empty stages on the gate config,
        # an omitted stages key in gate_config and explicit stages: []
        # in ci_config inherit matching default_stages and pass parity.
        gate_config = self._config({"shared-hook": {}})
        gate_config["default_stages"] = ["pre-commit"]
        ci_config = self._config({"shared-hook": {"stages": []}})
        ci_config["default_stages"] = ["pre-commit"]

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_inherits_default_stages_when_both_configs_use_explicit_empty_stages(
        self,
    ) -> None:
        # When both configurations define explicit stages: [], both
        # inherit their respective top-level default_stages and pass
        # parity when those default_stages match.
        gate_config = self._config({"shared-hook": {"stages": []}})
        gate_config["default_stages"] = ["pre-commit"]
        ci_config = self._config({"shared-hook": {"stages": []}})
        ci_config["default_stages"] = ["pre-commit"]

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_detects_default_stages_mismatch_with_explicit_empty_stages(
        self,
    ) -> None:
        # An explicit stages: [] still inherits the configuration's
        # top-level default_stages; when the two configurations'
        # top-level default_stages diverge, the inherited stages
        # diverge too, even though one side names stages explicitly as
        # empty.
        gate_config = self._config({"shared-hook": {"stages": []}})
        gate_config["default_stages"] = ["pre-commit"]
        ci_config = self._config({"shared-hook": {}})
        ci_config["default_stages"] = ["pre-push"]

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("hook 'shared-hook' stages mismatch", message)

    def test_check_parity_passes_with_migrated_legacy_stage_names(self) -> None:
        # Legacy stage names ("commit", "push", "merge-commit") migrate
        # to canonical equivalents ("pre-commit", "pre-push",
        # "pre-merge-commit") in pre-commit itself (#917); a hook
        # using the legacy spelling and one using the canonical
        # spelling are execution-equivalent and must not be reported
        # as a mismatch.
        gate_config = self._config(
            {"shared-hook": {"stages": ["commit", "push", "merge-commit"]}}
        )
        ci_config = self._config(
            {"shared-hook": {"stages": ["pre-push", "pre-merge-commit", "pre-commit"]}}
        )

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_inherits_migrated_legacy_default_stages(self) -> None:
        # Legacy aliases in top-level default_stages must also
        # normalize before inheritance (#917): a hook that omits
        # stages: inherits the migrated canonical name, so a legacy
        # default_stages and a canonical default_stages that migrate to
        # the same value pass parity.
        gate_config = self._config({"shared-hook": {}})
        gate_config["default_stages"] = ["commit"]
        ci_config = self._config({"shared-hook": {}})
        ci_config["default_stages"] = ["pre-commit"]

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_detects_divergent_canonical_stages_after_migration(
        self,
    ) -> None:
        # Migration must not collapse genuinely divergent stages: a
        # legacy alias that migrates to "pre-commit" still mismatches
        # a hook declaring the unrelated canonical stage "pre-push".
        gate_config = self._config({"shared-hook": {"stages": ["commit"]}})
        ci_config = self._config({"shared-hook": {"stages": ["pre-push"]}})

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("hook 'shared-hook' stages mismatch", message)

    def test_check_parity_detects_explicit_empty_types_vs_omitted_types(
        self,
    ) -> None:
        # An explicit types: [] normalizes to () while an omitted
        # types: key normalizes to pre-commit's own default, ("file",)
        # (#868); the two must not be treated as equivalent.
        gate_config = self._config({"shared-hook": {"types": []}})
        ci_config = self._config({"shared-hook": {}})

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("hook 'shared-hook' types mismatch", message)

    def test_missing_pre_commit_binary_fails_with_the_pinned_version(self) -> None:
        # A missing pre-commit binary must not raise a traceback; the
        # error names the pinned version to install.
        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = FileNotFoundError("pre-commit")
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("cannot run pre-commit", message)
        self.assertIn(checker.PRE_COMMIT_VERSION, message)
        self.assertIn("--print-pre-commit-version", message)

    def test_validate_config_failure_propagates_exit_code(self) -> None:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=1)
            rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)

    def test_ci_config_validate_failure_propagates(self) -> None:
        # The gate configuration validates, the CI configuration does
        # not: both run and the CI failure decides the exit code.
        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                subprocess.CompletedProcess(args=[], returncode=0),
                subprocess.CompletedProcess(args=[], returncode=1),
            ]
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        self.assertEqual(2, mock_run.call_count)
        self.assertNotIn("PARITY CHECK PASSED", buf.getvalue())

    def test_absent_ci_config_validates_only_the_gate_config(self) -> None:
        # Merge skew: without .github/pre-commit-ci.yaml only the gate
        # configuration is validated and named.
        with (
            patch.object(
                checker, "_existing_config_paths", return_value=[checker.CONFIG_PATH]
            ),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(
            [self._validate_call(checker.CONFIG_PATH)], mock_run.call_args_list
        )
        message = buf.getvalue()
        self.assertIn("PARITY CHECK PASSED", message)
        self.assertIn(".pre-commit-config.yaml", message)
        self.assertNotIn(".github/pre-commit-ci.yaml", message)

    def test_check_parity_detects_top_level_files_mismatch(self) -> None:
        # A top-level files: filter diverges between the gate and CI
        # configurations: parity fails and the mismatch is named
        # (issue #918).
        gate_config: dict[str, object] = {"files": r"\.py$", "repos": []}
        ci_config: dict[str, object] = {"repos": []}

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("top-level files mismatch", message)
        self.assertIn(r"\.py$", message)

    def test_check_parity_detects_top_level_exclude_mismatch(self) -> None:
        # A top-level exclude: filter diverges between the gate and CI
        # configurations: parity fails and the mismatch is named
        # (issue #918).
        gate_config: dict[str, object] = {"exclude": r"^vendor/", "repos": []}
        ci_config: dict[str, object] = {"repos": []}

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("top-level exclude mismatch", message)
        self.assertIn("^vendor/", message)

    def test_check_parity_detects_omitted_vs_explicit_empty_top_level_exclude(
        self,
    ) -> None:
        # An omitted top-level exclude normalizes to r"^$" (matches
        # nothing), whereas an explicit exclude: "" matches all paths.
        # The parity check must detect this divergence rather than
        # collapsing both to the empty string (issue #918).
        gate_config: dict[str, object] = {"repos": []}
        ci_config: dict[str, object] = {"exclude": "", "repos": []}

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(1, rc)
        message = buf.getvalue()
        self.assertIn("PARITY CHECK FAILED", message)
        self.assertIn("top-level exclude mismatch", message)

    def test_check_parity_passes_when_top_level_filters_match(self) -> None:
        # Both configurations declare identical top-level files/exclude
        # filters: parity passes cleanly (issue #918).
        gate_config: dict[str, object] = {
            "files": r"\.py$",
            "exclude": r"^vendor/",
            "repos": [],
        }
        ci_config: dict[str, object] = {
            "files": r"\.py$",
            "exclude": r"^vendor/",
            "repos": [],
        }

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())

    def test_check_parity_passes_when_both_configs_omit_top_level_filters(
        self,
    ) -> None:
        # Both configurations omit top-level files/exclude: parity
        # passes cleanly (issue #918). This is also exercised
        # implicitly by setUp's default {} config, but is asserted
        # explicitly here for the top-level filter check itself.
        gate_config: dict[str, object] = {"repos": []}
        ci_config: dict[str, object] = {"repos": []}

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.object(checker, "_load_config", side_effect=_config_for_path),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--check-parity"])
        self.assertEqual(0, rc)
        self.assertEqual(self._PARITY_SUCCESS_LINE, buf.getvalue())


class GateOnlyCheckParityConflictTests(unittest.TestCase):
    """``--gate-only`` and ``--check-parity`` are mutually exclusive.

    ``--check-parity`` always compares both configurations, so
    narrowing the scope to the gate alone makes no sense (issue #1116).

    If rejection regresses, ``_check_parity`` runs for real and prints
    its "PARITY CHECK PASSED" line to stdout (issue #1189), so this
    redirects stdout alongside stderr to keep a regression's test
    failure output clean.
    """

    def test_combining_the_flags_is_a_parser_error(self) -> None:
        buf_stderr = io.StringIO()
        buf_stdout = io.StringIO()
        with (
            contextlib.redirect_stderr(buf_stderr),
            contextlib.redirect_stdout(buf_stdout),
            patch("subprocess.run") as mock_run,
            self.assertRaises(SystemExit) as raised,
        ):
            checker.main(["--gate-only", "--check-parity"])
        self.assertEqual(2, raised.exception.code)
        mock_run.assert_not_called()
        self.assertIn("cannot be combined with", buf_stderr.getvalue())


class GateOnlyDiffProfileConflictTests(unittest.TestCase):
    """``--gate-only`` and ``--diff-profile`` are mutually exclusive.

    ``--diff-profile`` evaluates the split-gate path profile and exits
    without running hooks, so combining it with ``--gate-only`` makes
    no sense (issue #1116).
    """

    def test_combining_the_flags_is_a_parser_error(self) -> None:
        for flags in (
            ["--gate-only", "--diff-profile"],
            ["--gate-only", "--diff-profile", "main"],
            ["--diff-profile", "--gate-only"],
        ):
            with self.subTest(flags=flags):
                buf = io.StringIO()
                with (
                    contextlib.redirect_stderr(buf),
                    patch("subprocess.run") as mock_run,
                    self.assertRaises(SystemExit) as raised,
                ):
                    checker.main(flags)
                self.assertEqual(2, raised.exception.code)
                mock_run.assert_not_called()
                self.assertIn("cannot be combined with", buf.getvalue())


class GateOnlyCheckNonClosingConflictTests(unittest.TestCase):
    """``--gate-only`` and ``--check-non-closing`` are mutually exclusive.

    ``--check-non-closing`` evaluates commit messages for closing
    references and exits without running hooks, so combining it with
    ``--gate-only`` makes no sense (issue #1153).
    """

    def test_combining_the_flags_is_a_parser_error(self) -> None:
        for flags in (
            ["--gate-only", "--check-non-closing"],
            ["--gate-only", "--check-non-closing", "main"],
            ["--check-non-closing", "--gate-only"],
        ):
            with self.subTest(flags=flags):
                buf = io.StringIO()
                with (
                    contextlib.redirect_stderr(buf),
                    patch("subprocess.run") as mock_run,
                    self.assertRaises(SystemExit) as raised,
                ):
                    checker.main(flags)
                self.assertEqual(2, raised.exception.code)
                mock_run.assert_not_called()
                self.assertIn("cannot be combined with", buf.getvalue())


class ModeExclusivityMatrixTests(unittest.TestCase):
    """Every mutually exclusive mode and scope flag pair is rejected.

    The ad-hoc classes above (``GateOnlyCheckParityConflictTests``,
    ``GateOnlyDiffProfileConflictTests``,
    ``GateOnlyCheckNonClosingConflictTests``) each pin one known
    conflict pair. PR #1101 and PR #1122 independently added
    ``--diff-profile`` and ``--gate-only``; because mode-exclusivity
    validation was fragmented between two helpers, the pair went
    unchecked and ``--gate-only`` was silently dropped (issue #1163).
    This table-driven matrix instead enumerates every pair across the
    full run-mode inventory, so a future flag added to ``EXCLUSIVE_MODES``
    is automatically checked against all the others without a new
    hand-written test class. ``EXCLUSIVE_MODES`` itself is asserted
    against ``_exclusive_mode_count`` (``test_mode_inventory_parity``);
    it is not automatically extended when a new mode flag is added to
    ``_exclusive_mode_count`` in ``scripts/lint.py``, so that assertion
    is what catches a forgotten update here.
    """

    EXCLUSIVE_MODES: ClassVar[list[list[str]]] = [
        ["--check-parity"],
        ["--all-files"],
        ["--files", "scripts/lint.py"],
        ["--print-pre-commit-version"],
        ["--print-fullsend-pre-commit-version"],
        ["--diff-profile"],
        ["--check-non-closing"],
    ]

    INCOMPATIBLE_SCOPE_PAIRS: ClassVar[list[tuple[list[str], list[str]]]] = [
        (["--gate-only"], ["--check-parity"]),
        (["--gate-only"], ["--diff-profile"]),
        (["--gate-only"], ["--check-non-closing"]),
        (["--gate-only"], ["--print-pre-commit-version"]),
        (["--gate-only"], ["--print-fullsend-pre-commit-version"]),
    ]

    def _assert_rejected(self, flags: list[str]) -> None:
        buf_stderr = io.StringIO()
        buf_stdout = io.StringIO()
        with (
            contextlib.redirect_stderr(buf_stderr),
            contextlib.redirect_stdout(buf_stdout),
            patch("subprocess.run") as mock_run,
            self.assertRaises(SystemExit) as raised,
        ):
            checker.main(flags)
        self.assertEqual(2, raised.exception.code)
        mock_run.assert_not_called()
        stderr = buf_stderr.getvalue()
        self.assertTrue(
            "cannot be combined with" in stderr
            or "not allowed with argument" in stderr,
            stderr,
        )

    def test_pairwise_exclusive_modes_rejected(self) -> None:
        for flags_a, flags_b in itertools.combinations(self.EXCLUSIVE_MODES, 2):
            for ordering in (flags_a + flags_b, flags_b + flags_a):
                with self.subTest(flags=ordering):
                    self._assert_rejected(ordering)

    def test_incompatible_scope_pairs_rejected(self) -> None:
        for flags_a, flags_b in self.INCOMPATIBLE_SCOPE_PAIRS:
            for ordering in (flags_a + flags_b, flags_b + flags_a):
                with self.subTest(flags=ordering):
                    self._assert_rejected(ordering)

    def test_mode_inventory_parity(self) -> None:
        """Every ``args`` attribute ``_exclusive_mode_count`` counts is in ``EXCLUSIVE_MODES``.

        Parses ``_exclusive_mode_count``'s own source for ``args.<attr>``
        accesses, rather than duplicating a hand-maintained flag list in
        this test, so a flag added to ``_exclusive_mode_count`` without a
        matching ``EXCLUSIVE_MODES`` entry is caught mechanically instead
        of depending on this test also being updated (issue #1189).
        """
        source = textwrap.dedent(inspect.getsource(checker._exclusive_mode_count))
        tree = ast.parse(source)
        counted_attrs = {
            node.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "args"
        }
        counted_flags = {f"--{attr.replace('_', '-')}" for attr in counted_attrs}
        matrix_flags = {flags[0] for flags in self.EXCLUSIVE_MODES}
        missing = counted_flags - matrix_flags
        self.assertFalse(
            missing,
            "flags counted by _exclusive_mode_count but missing from "
            f"EXCLUSIVE_MODES: {sorted(missing)}",
        )


_SAMPLE_PRE_COMMIT_OUTPUT = (
    "trim trailing whitespace.................................................Passed\n"
    "fix end of files.........................................................Passed\n"
    "check yaml...........................................(no files to check)Skipped\n"
    "test-markdown-gate-parity............................(no files to check)Skipped\n"
    "ruff.....................................................................Failed\n"
    "- hook id: ruff\n"
    "- exit code: 1\n"
    "\n"
    "scripts/x.py:1:1: F401 imported but unused\n"
)


class HookCountsTests(unittest.TestCase):
    """``_HookCounts`` tallies hook terminal states from ``pre-commit`` output."""

    def _count(self, output: str) -> tuple[int, int, int]:
        counts = checker._HookCounts()
        for line in output.splitlines(keepends=True):
            counts.add_line(line)
        return counts.passed, counts.skipped, counts.failed

    def test_counts_each_terminal_state(self) -> None:
        self.assertEqual((2, 2, 1), self._count(_SAMPLE_PRE_COMMIT_OUTPUT))

    def test_ignores_detail_and_hook_output_lines(self) -> None:
        output = "- hook id: x\n- duration: 0.1s\nall tests Passed\n\nPassed\n"
        self.assertEqual((0, 0, 0), self._count(output))

    def test_counts_colored_status_lines(self) -> None:
        output = (
            "ruff..........................................................\x1b[42mPassed\x1b[m\n"
            "check yaml....................(no files to check)\x1b[43;30mSkipped\x1b[m\n"
            "mypy...........................................................\x1b[41mFailed\x1b[m\n"
        )
        self.assertEqual((1, 1, 1), self._count(output))

    def test_summary_names_the_configuration(self) -> None:
        counts = checker._HookCounts()
        counts.passed, counts.skipped, counts.failed = 16, 38, 0
        self.assertEqual(
            "[.pre-commit-config.yaml] 16 passed, 38 skipped, 0 failed",
            counts.summary(checker.CONFIG_PATH),
        )


class _NotifyingStringIO(io.StringIO):
    """``io.StringIO`` that signals a ``threading.Event`` on every write.

    Lets a test wait for the reader thread to flush a specific chunk
    before proceeding, instead of polling ``getvalue()`` in a
    wall-clock sleep loop that races the thread under CPU load.

    ``written`` is a one-shot event: once set by the first write, it
    stays set, so a second ``written.wait()`` returns immediately
    without waiting for a subsequent write. This is sufficient for a
    test that waits for a single chunk, as
    ``test_forwards_a_partial_line_before_the_hook_finishes`` does. A
    test that needs to wait for more than one write must call
    ``written.clear()`` between waits to re-arm the event.
    """

    def __init__(self) -> None:
        super().__init__()
        self.written = threading.Event()

    def write(self, s: str) -> int:
        n = super().write(s)
        self.written.set()
        return n


class RunPreCommitCountingTests(unittest.TestCase):
    """``_run_pre_commit`` forwards output live, tallies it, and keeps the exit code."""

    def _run(self, script: str) -> tuple[int | None, checker._HookCounts, str]:
        counts = checker._HookCounts()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = checker._run_pre_commit([sys.executable, "-c", script], counts)
        return rc, counts, buf.getvalue()

    def test_forwards_output_unchanged_and_counts_it(self) -> None:
        script = f"import sys; sys.stdout.write({_SAMPLE_PRE_COMMIT_OUTPUT!r})"
        rc, counts, forwarded = self._run(script)
        self.assertEqual(0, rc)
        self.assertEqual(_SAMPLE_PRE_COMMIT_OUTPUT, forwarded)
        self.assertEqual((2, 2, 1), (counts.passed, counts.skipped, counts.failed))

    def test_exit_code_propagates(self) -> None:
        rc, counts, _ = self._run("import sys; print('a....Failed'); sys.exit(3)")
        self.assertEqual(3, rc)
        self.assertEqual(1, counts.failed)

    def test_launch_failure_returns_none_and_still_joins_the_reader(self) -> None:
        counts = checker._HookCounts()
        with patch("subprocess.run", side_effect=FileNotFoundError):
            rc = checker._run_pre_commit(["pre-commit"], counts)
        self.assertIsNone(rc)
        self.assertEqual((0, 0, 0), (counts.passed, counts.skipped, counts.failed))

    def test_without_counts_the_child_inherits_stdout(self) -> None:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            checker._run_pre_commit(["pre-commit", "validate-config", "x"])
        mock_run.assert_called_once_with(
            ["pre-commit", "validate-config", "x"],
            cwd=str(checker.REPO_ROOT),
            check=False,
        )

    @staticmethod
    @contextlib.contextmanager
    def _reader_thread(
        counts: checker._HookCounts, buf: io.StringIO | None = None
    ) -> Iterator[tuple[int, io.StringIO]]:
        """Run ``_forward_and_count`` on a background thread over a fresh pipe.

        Yields ``(write_fd, buf)``: the pipe's write end for the caller
        to write chunks to, and the buffer the reader thread's stdout is
        redirected into (a fresh ``io.StringIO`` unless *buf* is given).
        Closing ``write_fd`` and joining the reader thread on exit
        drives ``_forward_and_count`` to its EOF path, tallying any
        buffered partial line.
        """
        if buf is None:
            buf = io.StringIO()
        read_fd, write_fd = os.pipe()

        def _target() -> None:
            with contextlib.redirect_stdout(buf):
                checker._forward_and_count(read_fd, counts)

        reader = threading.Thread(target=_target)
        reader.start()
        try:
            yield write_fd, buf
        finally:
            os.close(write_fd)
            reader.join(timeout=5)

    def test_forwards_a_partial_line_before_the_hook_finishes(self) -> None:
        """A hook's name and dots appear on stdout before its outcome line.

        ``pre-commit`` writes this prefix without a trailing newline and
        only writes the outcome once the hook finishes. Line-buffered
        iteration (``for line in reader:``) would hold the prefix back
        until the newline arrived; unbuffered chunk forwarding must not.
        A ``threading.Event`` set on every write to the buffer lets this
        test wait precisely for the prefix to be forwarded instead of
        polling ``getvalue()`` in a wall-clock sleep loop.
        """
        counts = checker._HookCounts()
        buf = _NotifyingStringIO()
        prefix = "slow-hook" + "." * 60
        with self._reader_thread(counts, buf) as (write_fd, _buf):
            os.write(write_fd, prefix.encode())
            self.assertTrue(
                buf.written.wait(timeout=5),
                "partial line was not forwarded before EOF",
            )
            # The outcome has not arrived yet, so the hook is not tallied.
            self.assertEqual((0, 0, 0), (counts.passed, counts.skipped, counts.failed))
            os.write(write_fd, b"Passed\n")
        self.assertEqual(prefix + "Passed\n", buf.getvalue())
        self.assertEqual((1, 0, 0), (counts.passed, counts.skipped, counts.failed))

    def test_tallies_a_trailing_partial_line_at_eof(self) -> None:
        counts = checker._HookCounts()
        with self._reader_thread(counts) as (write_fd, buf):
            os.write(write_fd, b"a....Passed")
        self.assertEqual("a....Passed", buf.getvalue())
        self.assertEqual((1, 0, 0), (counts.passed, counts.skipped, counts.failed))

    def test_decodes_a_multibyte_character_split_across_chunks(self) -> None:
        """A UTF-8 character split across two pipe reads still decodes correctly.

        Patches ``os.read`` to hand back the split chunks as discrete
        return values instead of pacing real pipe writes with
        ``time.sleep``: on a busy runner, two sleep-paced writes can
        still coalesce into a single ``os.read``, letting the test pass
        without ever exercising the incremental decoder across a chunk
        boundary.
        """
        eacute = "\u00e9".encode()  # 2-byte UTF-8 sequence: b'\xc3\xa9'
        first_chunk = b"caf" + eacute[:1]
        second_chunk = eacute[1:] + b"...Passed\n"
        counts = checker._HookCounts()
        buf = io.StringIO()
        read_fd, write_fd = os.pipe()
        try:
            with (
                contextlib.redirect_stdout(buf),
                patch(
                    "os.read", side_effect=[first_chunk, second_chunk, b""]
                ) as mock_read,
            ):
                checker._forward_and_count(read_fd, counts)
        finally:
            os.close(write_fd)
        # Two discrete chunks carry the split character, then an empty
        # read signals EOF. Mocking os.read itself, rather than racing a
        # reader thread against sleep-paced pipe writes, makes the two
        # data chunks coalescing into one read structurally impossible.
        self.assertEqual(3, mock_read.call_count)
        self.assertEqual("caf\u00e9...Passed\n", buf.getvalue())
        self.assertEqual((1, 0, 0), (counts.passed, counts.skipped, counts.failed))

    def test_child_env_requests_color_and_width_only_on_a_terminal(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("sys.stdout.isatty", return_value=True, create=True),
            patch("shutil.get_terminal_size", return_value=os.terminal_size((120, 30))),
        ):
            env = checker._child_env()
        self.assertEqual("always", env["PRE_COMMIT_COLOR"])
        self.assertEqual("120", env["COLUMNS"])
        with (
            patch.dict(os.environ, {"PRE_COMMIT_COLOR": "never"}, clear=True),
            patch("sys.stdout.isatty", return_value=False, create=True),
        ):
            env = checker._child_env()
        self.assertEqual({"PRE_COMMIT_COLOR": "never"}, env)


class RunEachConfigSummaryTests(unittest.TestCase):
    """``_run_each_config`` prints one count line per configuration that launched."""

    @staticmethod
    def _fake_run(outputs: list[tuple[str, int | None]]):
        queue = iter(outputs)

        def fake(argv: list[str], counts: checker._HookCounts | None = None):
            output, rc = next(queue)
            for line in output.splitlines(keepends=True):
                counts.add_line(line)
            return rc

        return fake

    def test_prints_a_summary_line_per_configuration(self) -> None:
        fake = self._fake_run([(_SAMPLE_PRE_COMMIT_OUTPUT, 1), ("a....Passed\n", 0)])
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(checker, "_run_pre_commit", side_effect=fake),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = checker._run_each_config(
                [checker.CONFIG_PATH, checker.CI_CONFIG_PATH], ["--all-files"]
            )
        self.assertEqual(1, rc)
        self.assertEqual(
            "[.pre-commit-config.yaml] 2 passed, 2 skipped, 1 failed\n"
            "[.github/pre-commit-ci.yaml] 1 passed, 0 skipped, 0 failed\n",
            out.getvalue(),
        )
        self.assertIn(
            "ERROR: these configurations failed: .pre-commit-config.yaml",
            err.getvalue(),
        )

    def test_a_configuration_that_could_not_launch_has_no_summary(self) -> None:
        fake = self._fake_run([("", None), ("a....Passed\n", 0)])
        out = io.StringIO()
        with (
            patch.object(checker, "_run_pre_commit", side_effect=fake),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rc = checker._run_each_config(
                [checker.CONFIG_PATH, checker.CI_CONFIG_PATH], ["--all-files"]
            )
        self.assertEqual(1, rc)
        self.assertEqual(
            "[.github/pre-commit-ci.yaml] 1 passed, 0 skipped, 0 failed\n",
            out.getvalue(),
        )


class PrintPreCommitVersionTests(unittest.TestCase):
    def test_prints_pinned_version_without_reading_config(self) -> None:
        def _fail_if_called(path: Path) -> None:
            self.fail("--print-pre-commit-version must not read the config")

        buf = io.StringIO()
        with (
            patch.object(checker, "_load_config", side_effect=_fail_if_called),
            patch("subprocess.run") as mock_run,
            contextlib.redirect_stdout(buf),
        ):
            rc = checker.main(["--print-pre-commit-version"])
        self.assertEqual(0, rc)
        self.assertRegex(checker.PRE_COMMIT_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertEqual(f"{checker.PRE_COMMIT_VERSION}\n", buf.getvalue())
        mock_run.assert_not_called()

    def test_print_version_rejects_mode_and_scope_flags(self) -> None:
        for flags in (
            ["--print-pre-commit-version", "--check-parity"],
            ["--print-pre-commit-version", "--all-files"],
            ["--print-pre-commit-version", "--files", "a.py"],
            ["--print-pre-commit-version", "--print-fullsend-pre-commit-version"],
            ["--print-pre-commit-version", "--gate-only"],
        ):
            with self.subTest(flags=flags):
                buf = io.StringIO()
                with (
                    contextlib.redirect_stderr(buf),
                    patch("subprocess.run") as mock_run,
                    self.assertRaises(SystemExit) as raised,
                ):
                    checker.main(flags)
                self.assertEqual(2, raised.exception.code)
                mock_run.assert_not_called()
                self.assertIn("cannot be combined with", buf.getvalue())

    def test_print_version_ignores_online_flags(self) -> None:
        # The print branch returns before online mode is computed, so
        # --online-if-ci must not change its behavior. CI is unset
        # here: without the early return, --online-if-ci would resolve
        # offline and set the zizmor flag before printing.
        buf = io.StringIO()
        with (
            patch.dict(os.environ, ci.clean_env(), clear=True),
            contextlib.redirect_stdout(buf),
            patch("subprocess.run") as mock_run,
        ):
            rc = checker.main(["--print-pre-commit-version", "--online-if-ci"])
            self.assertIsNone(os.environ.get("ZIZMOR_NO_ONLINE_AUDITS"))
        self.assertEqual(0, rc)
        self.assertEqual(f"{checker.PRE_COMMIT_VERSION}\n", buf.getvalue())
        mock_run.assert_not_called()


class PrintFullsendPreCommitVersionTests(unittest.TestCase):
    """``--print-fullsend-pre-commit-version`` mirrors the wrapper pin flag.

    The Fullsend pin is the version the sandbox image ships and the
    runner post-script installs when no executable resolves; the
    gate-rehearsal job installs it (ADR-0005).
    """

    def test_prints_fullsend_pin_without_reading_config(self) -> None:
        def _fail_if_called(path: Path) -> None:
            self.fail("--print-fullsend-pre-commit-version must not read the config")

        buf = io.StringIO()
        with (
            patch.object(checker, "_load_config", side_effect=_fail_if_called),
            patch("subprocess.run") as mock_run,
            contextlib.redirect_stdout(buf),
        ):
            rc = checker.main(["--print-fullsend-pre-commit-version"])
        self.assertEqual(0, rc)
        self.assertRegex(checker.FULLSEND_PRE_COMMIT_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertEqual(f"{checker.FULLSEND_PRE_COMMIT_VERSION}\n", buf.getvalue())
        mock_run.assert_not_called()

    def test_print_fullsend_version_rejects_mode_and_scope_flags(self) -> None:
        for flags in (
            ["--print-fullsend-pre-commit-version", "--check-parity"],
            ["--print-fullsend-pre-commit-version", "--all-files"],
            ["--print-fullsend-pre-commit-version", "--files", "a.py"],
            ["--print-fullsend-pre-commit-version", "--print-pre-commit-version"],
            ["--print-fullsend-pre-commit-version", "--gate-only"],
        ):
            with self.subTest(flags=flags):
                buf = io.StringIO()
                with (
                    contextlib.redirect_stderr(buf),
                    patch("subprocess.run") as mock_run,
                    self.assertRaises(SystemExit) as raised,
                ):
                    checker.main(flags)
                self.assertEqual(2, raised.exception.code)
                mock_run.assert_not_called()
                self.assertIn("cannot be combined with", buf.getvalue())


class DiffProfileTests(unittest.TestCase):
    """``--diff-profile`` delegates to ``ci/run.py profile`` as a subprocess.

    ``ci/run.py profile`` itself is exercised in ``ci/test_run.py``; these
    tests only cover the argument wiring and subprocess invocation this
    module adds (issue #1075).
    """

    def _expected_command(self) -> list[str]:
        return [sys.executable, str(checker.REPO_ROOT / "ci" / "run.py"), "profile"]

    def test_invokes_ci_run_profile_without_a_base_override(self) -> None:
        with patch.dict(os.environ, {"PROTOBOT_SPLIT_GATE_BASE": "inherited"}):
            with patch("subprocess.run") as mock_run:
                mock_run.return_value = subprocess.CompletedProcess(
                    args=[], returncode=0
                )
                rc = checker.main(["--diff-profile"])
            self.assertEqual(0, rc)
            mock_run.assert_called_once()
            args, kwargs = mock_run.call_args
            self.assertEqual((self._expected_command(),), args)
            self.assertEqual(str(checker.REPO_ROOT), kwargs["cwd"])
            self.assertFalse(kwargs["check"])
            self.assertNotIn("PROTOBOT_SPLIT_GATE_BASE", kwargs["env"])

    def test_sets_the_explicit_base_override(self) -> None:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            rc = checker.main(["--diff-profile", "origin/main"])
        self.assertEqual(0, rc)
        _, kwargs = mock_run.call_args
        self.assertEqual("origin/main", kwargs["env"]["PROTOBOT_SPLIT_GATE_BASE"])

    def test_propagates_the_mixed_diff_exit_status(self) -> None:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=1)
            rc = checker.main(["--diff-profile", "main"])
        self.assertEqual(1, rc)

    def test_reports_a_launch_failure(self) -> None:
        buf = io.StringIO()
        with (
            patch("subprocess.run", side_effect=OSError("no such file")),
            contextlib.redirect_stderr(buf),
        ):
            rc = checker.main(["--diff-profile"])
        self.assertEqual(1, rc)
        self.assertIn("cannot run ci/run.py profile", buf.getvalue())

    def test_rejects_mode_and_scope_flags(self) -> None:
        for flags in (
            ["--diff-profile", "--check-parity"],
            ["--diff-profile", "--all-files"],
            ["--diff-profile", "--files", "a.py"],
            ["--diff-profile", "--print-pre-commit-version"],
            ["--diff-profile", "--print-fullsend-pre-commit-version"],
            ["--print-pre-commit-version", "--diff-profile"],
            ["--print-fullsend-pre-commit-version", "--diff-profile"],
            ["--print-pre-commit-version", "--print-fullsend-pre-commit-version"],
            ["--print-fullsend-pre-commit-version", "--print-pre-commit-version"],
        ):
            with self.subTest(flags=flags):
                buf = io.StringIO()
                with (
                    contextlib.redirect_stderr(buf),
                    patch("subprocess.run") as mock_run,
                    self.assertRaises(SystemExit) as raised,
                ):
                    checker.main(flags)
                self.assertEqual(2, raised.exception.code)
                mock_run.assert_not_called()
                self.assertIn("cannot be combined with", buf.getvalue())


class CheckNonClosingTests(unittest.TestCase):
    """``--check-non-closing`` delegates to ``ci/run.py non-closing``.

    ``ci/run.py non-closing`` itself is exercised in ``ci/test_run.py``;
    these tests only cover the argument wiring and subprocess invocation
    this module adds (issue #1153).
    """

    def _expected_command(self) -> list[str]:
        return [
            sys.executable,
            str(checker.REPO_ROOT / "ci" / "run.py"),
            "non-closing",
        ]

    def test_invokes_ci_run_non_closing_without_a_base_override(self) -> None:
        with patch.dict(os.environ, {"PROTOBOT_SPLIT_GATE_BASE": "inherited"}):
            with patch("subprocess.run") as mock_run:
                mock_run.return_value = subprocess.CompletedProcess(
                    args=[], returncode=0
                )
                rc = checker.main(["--check-non-closing"])
            self.assertEqual(0, rc)
            mock_run.assert_called_once()
            args, kwargs = mock_run.call_args
            self.assertEqual((self._expected_command(),), args)
            self.assertEqual(str(checker.REPO_ROOT), kwargs["cwd"])
            self.assertFalse(kwargs["check"])
            self.assertNotIn("PROTOBOT_SPLIT_GATE_BASE", kwargs["env"])

    def test_sets_the_explicit_base_override(self) -> None:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            rc = checker.main(["--check-non-closing", "origin/main"])
        self.assertEqual(0, rc)
        _, kwargs = mock_run.call_args
        self.assertEqual("origin/main", kwargs["env"]["PROTOBOT_SPLIT_GATE_BASE"])

    def test_propagates_the_violation_exit_status(self) -> None:
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=1)
            rc = checker.main(["--check-non-closing", "main"])
        self.assertEqual(1, rc)

    def test_reports_a_launch_failure(self) -> None:
        buf = io.StringIO()
        with (
            patch("subprocess.run", side_effect=OSError("no such file")),
            contextlib.redirect_stderr(buf),
        ):
            rc = checker.main(["--check-non-closing"])
        self.assertEqual(1, rc)
        self.assertIn("cannot run ci/run.py non-closing", buf.getvalue())

    def test_rejects_mode_and_scope_flags(self) -> None:
        for flags in (
            ["--check-non-closing", "--check-parity"],
            ["--check-non-closing", "--all-files"],
            ["--check-non-closing", "--files", "a.py"],
            ["--check-non-closing", "--print-pre-commit-version"],
            ["--check-non-closing", "--print-fullsend-pre-commit-version"],
            ["--check-non-closing", "--diff-profile"],
            ["--diff-profile", "--check-non-closing"],
            ["--print-pre-commit-version", "--check-non-closing"],
            ["--print-fullsend-pre-commit-version", "--check-non-closing"],
        ):
            with self.subTest(flags=flags):
                buf = io.StringIO()
                with (
                    contextlib.redirect_stderr(buf),
                    patch("subprocess.run") as mock_run,
                    self.assertRaises(SystemExit) as raised,
                ):
                    checker.main(flags)
                self.assertEqual(2, raised.exception.code)
                mock_run.assert_not_called()
                self.assertIn("cannot be combined with", buf.getvalue())


class MainCiInvocationTests(unittest.TestCase):
    """The CI invocation must work without reading any configuration.

    CI runs ``python3 scripts/lint.py --all-files --online-if-ci``
    under ``CI=true``. That path must read no configuration (so it
    needs no PyYAML), must not force zizmor's audits offline, and must
    still run one ``pre-commit run --config <path>`` invocation per
    existing configuration.
    """

    def _ci_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["CI"] = "true"
        env.pop("ZIZMOR_NO_ONLINE_AUDITS", None)
        return env

    def test_ci_invocation_runs_pre_commit_without_config(self) -> None:
        def _fail_if_called(path: Path) -> None:
            self.fail("the CI invocation must not read the config")

        with (
            patch.dict(os.environ, self._ci_env(), clear=True),
            patch.object(
                checker,
                "_existing_config_paths",
                return_value=[checker.CONFIG_PATH, checker.CI_CONFIG_PATH],
            ),
            patch.object(checker, "_load_config", side_effect=_fail_if_called),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            checker.main(["--all-files", "--online-if-ci"])
            # Assert inside the patch: the wrapper must not set the
            # zizmor flag for this online run.
            self.assertIsNone(os.environ.get("ZIZMOR_NO_ONLINE_AUDITS"))
        self.assertEqual(
            [
                call(
                    [
                        "pre-commit",
                        "run",
                        "--config",
                        str(checker.CONFIG_PATH),
                        "--all-files",
                    ],
                    cwd=str(checker.REPO_ROOT),
                    check=False,
                    stdout=ANY,
                    env=ANY,
                ),
                call(
                    [
                        "pre-commit",
                        "run",
                        "--config",
                        str(checker.CI_CONFIG_PATH),
                        "--all-files",
                    ],
                    cwd=str(checker.REPO_ROOT),
                    check=False,
                    stdout=ANY,
                    env=ANY,
                ),
            ],
            mock_run.call_args_list,
        )

    def test_ci_invocation_with_files_scope_runs_without_config(self) -> None:
        def _fail_if_called(path: Path) -> None:
            self.fail("the CI invocation must not read the config")

        with (
            patch.dict(os.environ, self._ci_env(), clear=True),
            patch.object(
                checker,
                "_existing_config_paths",
                return_value=[checker.CONFIG_PATH, checker.CI_CONFIG_PATH],
            ),
            patch.object(checker, "_load_config", side_effect=_fail_if_called),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            checker.main(["--online-if-ci", "--files", "a.py", "b.yaml"])
            self.assertIsNone(os.environ.get("ZIZMOR_NO_ONLINE_AUDITS"))
        self.assertEqual(
            [
                call(
                    [
                        "pre-commit",
                        "run",
                        "--config",
                        str(checker.CONFIG_PATH),
                        "--files",
                        "a.py",
                        "b.yaml",
                    ],
                    cwd=str(checker.REPO_ROOT),
                    check=False,
                    stdout=ANY,
                    env=ANY,
                ),
                call(
                    [
                        "pre-commit",
                        "run",
                        "--config",
                        str(checker.CI_CONFIG_PATH),
                        "--files",
                        "a.py",
                        "b.yaml",
                    ],
                    cwd=str(checker.REPO_ROOT),
                    check=False,
                    stdout=ANY,
                    env=ANY,
                ),
            ],
            mock_run.call_args_list,
        )

    def test_ci_invocation_on_a_merge_skew_tree_runs_only_the_gate_config(self) -> None:
        # A branch that predates the cutover has no CI configuration:
        # the online CI invocation runs the gate configuration alone.
        def _fail_if_called(path: Path) -> None:
            self.fail("the CI invocation must not read the config")

        with (
            patch.dict(os.environ, self._ci_env(), clear=True),
            patch.object(
                checker, "_existing_config_paths", return_value=[checker.CONFIG_PATH]
            ),
            patch.object(checker, "_load_config", side_effect=_fail_if_called),
            patch("subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
            checker.main(["--all-files", "--online-if-ci"])
            self.assertIsNone(os.environ.get("ZIZMOR_NO_ONLINE_AUDITS"))
        mock_run.assert_called_once_with(
            [
                "pre-commit",
                "run",
                "--config",
                str(checker.CONFIG_PATH),
                "--all-files",
            ],
            cwd=str(checker.REPO_ROOT),
            check=False,
            stdout=ANY,
            env=ANY,
        )

    def test_online_bare_mode_reads_configs_only_for_the_always_run_decision(
        self,
    ) -> None:
        # Online bare mode with no changed files must decide whether
        # any configuration declares always_run; that decision may
        # read each configuration once, and nothing else may.
        gate_config = {"repos": [{"repo": "local", "hooks": [{"id": "x"}]}]}
        ci_config = {"repos": [{"repo": "local", "hooks": [{"id": "y"}]}]}

        def _config_for_path(path: Path) -> dict[str, object]:
            return gate_config if path == checker.CONFIG_PATH else ci_config

        with (
            patch.dict(os.environ, self._ci_env(), clear=True),
            patch.object(
                checker,
                "_existing_config_paths",
                return_value=[checker.CONFIG_PATH, checker.CI_CONFIG_PATH],
            ),
            patch.object(
                checker, "_load_config", side_effect=_config_for_path
            ) as mock_load_config,
            patch.object(checker, "_changed_files", return_value=[]),
            patch("subprocess.run") as mock_run,
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = checker.main(["--online-if-ci"])
            self.assertIsNone(os.environ.get("ZIZMOR_NO_ONLINE_AUDITS"))
        self.assertEqual(
            [call(checker.CONFIG_PATH), call(checker.CI_CONFIG_PATH)],
            mock_load_config.call_args_list,
        )
        mock_run.assert_not_called()
        self.assertEqual(0, rc)
        self.assertIn("No files to check.", buf.getvalue())


# A `run:` key line. Group 1 is the indentation; group 2 is an
# optional quote pair around the key; group 3 is the inline value, if
# any. YAML also accepts `"run":`, `'run':`, and `run :`, so the key
# may carry a quote pair and spaces before the colon. A step may also
# be a sequence item with no name (`- run:` or a `- run: |` block), so
# an optional `- ` item prefix is accepted.
_RUN_KEY_LINE = re.compile(
    r"""^([ \t]*)(?:-[ \t]+)?(["']?)run\2[ \t]*:(?:[ \t]+(.*))?$"""
)

# A top-level job key under `jobs:` (exactly two spaces of indent).
# shortcut: keys under `on:` and `permissions:` also sit at two
# spaces, but they never match a job id, so they only close the
# current job; upgrade to a YAML parser if the workflow ever nests a
# two-space scalar block that starts like a job key.
_JOB_KEY_LINE = re.compile(r"^  (?P<job>[A-Za-z0-9_-]+):(?:[ \t]|$)")


def _split_job(text: str, job_id: str) -> tuple[str, str]:
    """Return ``(job text, remaining text)`` for top-level job *job_id*.

    The job text covers the job key line and every line until the next
    top-level key; the remaining text is everything else, so commands
    extracted from it cannot come from *job_id*. Returns ``("", text)``
    when the job is absent.
    """
    job: list[str] = []
    rest: list[str] = []
    into_job = False
    for line in text.splitlines():
        key = _JOB_KEY_LINE.match(line)
        if key is not None:
            into_job = key.group("job") == job_id
        (job if into_job else rest).append(line)
    return "\n".join(job), "\n".join(rest)


# A direct `pre-commit run` invocation: the `pre-commit` command or
# the `-m pre_commit` module form, each followed by a `run` token.
# The lookarounds match whole tokens only. `x-pre-commit` and
# `run-all` do not match.
_DIRECT_PRE_COMMIT_RUN = re.compile(
    r"(?<![\w.-])(?:pre-commit|-m[ \t]+pre_commit)[ \t]+run(?![\w-])"
)


def _strip_line_comment(line: str) -> str:
    """Return *line* cut at its first comment start.

    A ``#`` starts a comment when it begins the line or follows a
    space or tab outside quotes. A ``#`` inside a quoted string
    (``echo "a # b"``) is shell data and stays. A ``#`` glued to a
    scalar (``a#b``) is data and stays.
    """
    quote = ""
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = ""
        elif char in ("'", '"'):
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] in " \t"):
            return line[:index]
    return line


def _without_yaml_comments(text: str) -> str:
    """Return *text* with the comment part of every line removed.

    Each line is cut at its first comment start, so a comment cannot
    hide a command from the contract guards: an unterminated quote
    keeps the rest of the line, which can only leave too much text,
    never too little.
    shortcut: escaped quotes toggle quote state, and a quote opened on
    one line does not carry to the next; upgrade to a real shell lexer
    if the workflow ever needs that precision.
    """
    return "\n".join(_strip_line_comment(line) for line in text.splitlines())


def _has_direct_pre_commit_run(text: str) -> bool:
    """Return whether *text* invokes ``pre-commit run`` directly.

    Comment parts are removed first, so an explanatory comment that
    names the old command does not count. The remaining text is
    searched for the ``pre-commit`` command or the ``-m pre_commit``
    module form followed by a ``run`` token, so prefixed and chained
    forms (``uv run pre-commit run -a``, ``python3 -m pre_commit run
    -a``, ``foo && pre-commit run``) are caught too.
    """
    return _DIRECT_PRE_COMMIT_RUN.search(_without_yaml_comments(text)) is not None


def _run_commands_by_step(text: str) -> list[list[str]]:
    """Return the ``run:`` command lines of *text*, grouped by step.

    Each ``run:`` key starts a new group holding that step's commands:
    the inline value, or every non-empty stripped line of the indented
    block that follows. A folded block scalar (``run: >``) joins its
    equally indented lines into one command, as YAML folds them; a
    literal block scalar (``run: |``) keeps one command per line. The
    key may be quoted or spaced
    (``"run":``, ``'run':``, ``run :``) and the step may be a
    sequence item with no name (``- run:``). A block ends at the first
    non-blank line that is not indented deeper than the ``run`` key
    itself: for a ``- run: |`` item the key sits after the dash, so a
    sibling field such as ``name:`` at the key's indentation ends the
    block instead of becoming a command. Comment parts are removed
    first, so a comment that names a command does not count and a step
    name never becomes a command. The helper parses text only, so the
    tests need no PyYAML.
    """
    groups: list[list[str]] = []
    lines = _without_yaml_comments(text).splitlines()
    index = 0
    while index < len(lines):
        key = _RUN_KEY_LINE.match(lines[index])
        if key is None:
            index += 1
            continue
        value = key.group(3) or ""
        # The column where the run key (or its quote) starts; a block
        # must be indented deeper than this, not merely deeper than a
        # sequence dash.
        block_prefix = " " * (key.start(2) + 1)
        commands: list[str] = []
        if value[:1] in ("|", ">"):
            folded = value[:1] == ">"
            block: list[str] = []
            index += 1
            while index < len(lines):
                block_line = lines[index]
                if block_line.strip() and not block_line.startswith(block_prefix):
                    break
                if block_line.strip():
                    block.append(block_line.strip())
                index += 1
            # A folded scalar (`run: >`) joins its equally indented
            # lines into one command, so a direct run split across them
            # cannot evade the contract. A literal scalar (`run: |`)
            # keeps one command per line.
            if folded and block:
                commands.append(" ".join(block))
            else:
                commands.extend(block)
        else:
            if value.strip():
                commands.append(value.strip())
            index += 1
        groups.append(commands)
    return groups


def _run_commands(text: str) -> list[str]:
    """Return the command lines of every ``run:`` value in *text*."""
    return [command for group in _run_commands_by_step(text) for command in group]


def _join_continuations(commands: list[str]) -> list[str]:
    """Join shell continuation lines into one command each.

    A line ending in a backslash continues on the next line, so
    ``env A=1 \\`` plus ``B=2 cmd`` is one ``env A=1 B=2 cmd``
    command. Comments are already removed by the extraction, so a
    comment between a line and its continuation cannot split it.
    """
    joined: list[str] = []
    pending = ""
    for command in commands:
        pending = f"{pending} {command}" if pending else command
        if pending.endswith("\\"):
            pending = pending[:-1].rstrip()
            continue
        joined.append(pending)
        pending = ""
    if pending:
        joined.append(pending)
    return joined


def _run_commands_joined(text: str) -> list[str]:
    """Return the ``run:`` commands of *text*, continuations joined.

    Joining happens inside each step's group, so a backslash at the
    end of one step's last line cannot merge it with the next step's
    first command.
    """
    return [
        command
        for group in _run_commands_by_step(text)
        for command in _join_continuations(group)
    ]


def _job_commands(text: str, job_id: str) -> list[str]:
    """Return the joined ``run:`` commands of one job."""
    return _run_commands_joined(_split_job(text, job_id)[0])


def _direct_run_commands(text: str) -> list[str]:
    """Return every joined ``run:`` command that runs ``pre-commit`` directly.

    Continuations are joined before the detection, so a direct run
    split across lines (``pre-commit \\`` then ``run -a``) cannot
    evade the contract. Every step form counts, including ``- run:``
    sequence items with no name.
    """
    return [
        command
        for command in _run_commands_joined(text)
        if _has_direct_pre_commit_run(command)
    ]


def _direct_run_invocations(commands: list[str]) -> list[str]:
    """Return every direct ``pre-commit run`` invocation in *commands*.

    One command line can hold several invocations — for example
    ``pre-commit run -a; pre-commit run -a`` — and each match counts.
    """
    return [
        match
        for command in commands
        for match in _DIRECT_PRE_COMMIT_RUN.findall(command)
    ]


_SHELL_SEPARATORS = frozenset((";", "&&", "||", "|", "&"))


def _task_invocation(arguments: list[str], target: str) -> list[str] | None:
    """Return *arguments* when they run *target* through ``ci/Makefile``."""
    make_at = None
    for index, argument in enumerate(arguments):
        if argument == "make":
            make_at = index
            break
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", argument) is None:
            return None
    if make_at is None:
        return None
    rest = arguments[make_at + 1 :]
    if rest[:3] != ["-f", "ci/Makefile", target]:
        return None
    return arguments


def _make_task_invocations(commands: list[str], target: str) -> list[list[str]]:
    """Return the arguments that run *target* through ``ci/Makefile``.

    Each command is split into shell command segments, so a compound
    command counts every invocation. The ``make`` token may be first or
    follow environment assignments (``FOO=bar make ...``). The
    ``-f ci/Makefile <target>`` sequence must be the leading make
    arguments, so a command that merely echoes or prints the task does
    not count.
    """
    invocations: list[list[str]] = []
    for command in commands:
        try:
            lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            tokens = list(lexer)
        except ValueError:
            continue
        segments: list[list[str]] = [[]]
        for token in tokens:
            if token in _SHELL_SEPARATORS:
                segments.append([])
            else:
                segments[-1].append(token)
        for segment in segments:
            invocation = _task_invocation(segment, target)
            if invocation is not None:
                invocations.append(invocation)
    return invocations


class MakeTaskInvocationTests(unittest.TestCase):
    def test_leading_environment_assignment_is_one_invocation(self) -> None:
        invocations = _make_task_invocations(
            ["FOO=bar make -f ci/Makefile rehearse-gate"], "rehearse-gate"
        )
        self.assertEqual(
            [["FOO=bar", "make", "-f", "ci/Makefile", "rehearse-gate"]],
            invocations,
        )

    def test_compound_command_counts_each_invocation(self) -> None:
        invocations = _make_task_invocations(
            ["make -f ci/Makefile rehearse-gate ; make -f ci/Makefile rehearse-gate"],
            "rehearse-gate",
        )
        self.assertEqual(2, len(invocations))

    def test_quoted_separator_does_not_split(self) -> None:
        invocations = _make_task_invocations(
            ['make -f ci/Makefile rehearse-gate "a;b"'], "rehearse-gate"
        )
        self.assertEqual(1, len(invocations))


class DirectPreCommitRunMatcherTests(unittest.TestCase):
    def test_detects_direct_invocations(self) -> None:
        for command in (
            "run: pre-commit run -a",
            "run: uv run pre-commit run -a",
            "run: python3 -m pre_commit run -a",
            "run: python -m pre_commit run -a",
            "echo x && python3 -m pre_commit run",
            "pre-commit run --all-files",
            "echo x && pre-commit run",
        ):
            with self.subTest(command=command):
                self.assertTrue(_has_direct_pre_commit_run(command))

    def test_ignores_the_wrapper_comments_and_other_subcommands(self) -> None:
        for line in (
            "run: python3 scripts/lint.py --all-files --online-if-ci",
            "# `pre-commit run -a` is no longer used",
            "run: pre-commit gc",
            "run: python3 -m pre_commit validate-config .pre-commit-config.yaml",
            "run: x-pre-commit run-all",
        ):
            with self.subTest(line=line):
                self.assertFalse(_has_direct_pre_commit_run(line))


class RunCommandsExtractionTests(unittest.TestCase):
    def test_extracts_inline_and_block_commands_and_drops_comments(self) -> None:
        snippet = (
            "      # run: echo not-a-command\n"
            "      - name: Run pre-commit checks\n"
            "        run: python3 scripts/lint.py --all-files --online-if-ci\n"
            "      - name: Install pre-commit\n"
            "        run: |\n"
            '          version="$(python3 scripts/lint.py'
            ' --print-pre-commit-version)"\n'
            '          # uv tool install "pre-commit==${version}"\n'
            '          uv tool install "pre-commit==${version}"\n'
            "      - name: Run pre-commit gc\n"
            "        run: pre-commit gc\n"
        )
        self.assertEqual(
            [
                "python3 scripts/lint.py --all-files --online-if-ci",
                'version="$(python3 scripts/lint.py --print-pre-commit-version)"',
                'uv tool install "pre-commit==${version}"',
                "pre-commit gc",
            ],
            _run_commands(snippet),
        )

    def test_step_name_is_not_extracted_as_a_command(self) -> None:
        snippet = "      - name: Run pre-commit gc\n        run: echo skipped\n"
        self.assertEqual(["echo skipped"], _run_commands(snippet))

    def test_quoted_and_spaced_run_keys_are_extracted(self) -> None:
        # YAML accepts "run":, 'run':, and run : spellings of the key;
        # none of them may hide a command from the contract guards.
        for key in ('"run":', "'run':", "run :", '"run" :'):
            with self.subTest(key=key):
                snippet = f"        {key} pre-commit gc\n"
                self.assertEqual(["pre-commit gc"], _run_commands(snippet))

    def test_quoted_hash_does_not_hide_a_direct_run(self) -> None:
        # A `#` inside quotes is shell data, not a comment. The
        # extracted command must stay whole so the matcher still
        # catches the direct run at its end.
        snippet = '        run: echo "a # b" && pre-commit run\n'
        commands = _run_commands(snippet)
        self.assertEqual(['echo "a # b" && pre-commit run'], commands)
        self.assertTrue(_has_direct_pre_commit_run(commands[0]))

    def test_comment_naming_the_wrapper_does_not_satisfy_the_contract(self) -> None:
        # The raw-text assertions passed on this snippet: the wrapper
        # command appears in a comment, and the executed command is a
        # module-form direct run.
        snippet = (
            "      # python3 scripts/lint.py --all-files --online-if-ci\n"
            "        run: python3 -m pre_commit run -a\n"
        )
        commands = _run_commands(snippet)
        self.assertNotIn("python3 scripts/lint.py --all-files --online-if-ci", commands)
        self.assertEqual(["python3 -m pre_commit run -a"], commands)
        self.assertTrue(_has_direct_pre_commit_run(commands[0]))


class RunCommandsByStepTests(unittest.TestCase):
    def test_groups_each_run_key_into_its_own_list(self) -> None:
        snippet = (
            "        run: python3 scripts/lint.py --all-files\n"
            "        run: |\n"
            "          echo one\n"
            "          echo two\n"
            "        run: pre-commit gc\n"
        )
        self.assertEqual(
            [
                ["python3 scripts/lint.py --all-files"],
                ["echo one", "echo two"],
                ["pre-commit gc"],
            ],
            _run_commands_by_step(snippet),
        )

    def test_sequence_item_run_steps_are_extracted(self) -> None:
        # GitHub allows a step as a sequence item with no name:
        # `- run: <command>` inline, and a `- run: |` block. Each is
        # its own group, and the direct-run matcher finds the command.
        snippet = (
            "      - run: pre-commit run --all-files\n"
            "      - run: |\n"
            "          env -i pre-commit run --all-files\n"
            "      - name: Named step\n"
            "        run: pre-commit gc\n"
        )
        self.assertEqual(
            [
                ["pre-commit run --all-files"],
                ["env -i pre-commit run --all-files"],
                ["pre-commit gc"],
            ],
            _run_commands_by_step(snippet),
        )
        for command in _run_commands(snippet):
            with self.subTest(command=command):
                if command != "pre-commit gc":
                    self.assertTrue(_has_direct_pre_commit_run(command))

    def test_unnamed_block_stops_at_sibling_keys(self) -> None:
        # A `- run: |` block ends at a sibling field at the run key's
        # indentation; the sibling value must not become a command,
        # even when its text names `pre-commit run`.
        snippet = (
            "      - run: |\n"
            "          echo only this\n"
            "        name: Explain pre-commit run\n"
            "      - name: Next step\n"
            "        run: pre-commit gc\n"
        )
        self.assertEqual(
            [
                ["echo only this"],
                ["pre-commit gc"],
            ],
            _run_commands_by_step(snippet),
        )
        # The name: value never reaches the commands, so the
        # outside-job direct-run check does not reject this workflow.
        commands = _run_commands(snippet)
        self.assertNotIn("name: Explain pre-commit run", commands)
        self.assertEqual(
            [], [command for command in commands if _has_direct_pre_commit_run(command)]
        )

    def test_join_continuations_merges_backslash_lines(self) -> None:
        self.assertEqual(
            ["env A=1 B=2 pre-commit run --all-files", "echo next"],
            _join_continuations(
                [
                    "env A=1 \\",
                    "B=2 pre-commit run --all-files",
                    "echo next",
                ]
            ),
        )

    def test_join_continuations_keeps_a_trailing_continuation(self) -> None:
        # A block that ends on a continuation still yields its command
        # instead of dropping it.
        self.assertEqual(
            ["env -i"],
            _join_continuations(["env -i \\"]),
        )


class SplitJobTests(unittest.TestCase):
    def test_separates_the_named_job_from_the_rest(self) -> None:
        text = (
            "on:\n"
            "  push:\n"
            "jobs:\n"
            "  pre-commit:\n"
            "    steps:\n"
            "      - run: python3 scripts/lint.py --all-files\n"
            "  gate-rehearsal:\n"
            "    steps:\n"
            "      - run: pre-commit run --all-files\n"
            "  ci-success:\n"
            "    steps:\n"
            "      - run: echo done\n"
        )
        job, rest = _split_job(text, "gate-rehearsal")
        self.assertIn("pre-commit run --all-files", job)
        self.assertNotIn("gate-rehearsal", rest)
        self.assertIn("python3 scripts/lint.py --all-files", rest)
        self.assertIn("echo done", rest)

    def test_absent_job_returns_nothing_removed(self) -> None:
        text = "jobs:\n  pre-commit:\n    steps:\n      - run: echo x\n"
        job, rest = _split_job(text, "gate-rehearsal")
        self.assertEqual("", job)
        self.assertEqual(text.rstrip("\n"), rest)


class CiWorkflowContractTests(unittest.TestCase):
    """The CI workflow binds its jobs to the ``ci/`` task layer.

    Every assertion inspects the executed ``run:`` command lines, not
    the raw file text, so comments and step names cannot satisfy it.
    No workflow file invokes ``pre-commit run`` directly: the
    ``gate-rehearsal`` job (ADR-0005 Decision item 3) runs the
    ``ci/`` rehearsal task instead, and that task runs
    ``scripts/rehearse_gate.py``, which owns the two runs and every
    environment guard. The guards themselves are unit tested in
    ``scripts/test_rehearse_gate.py``; the task invocation is unit
    tested in ``ci/test_run.py``.
    """

    _GATE_REHEARSAL_JOB = "gate-rehearsal"
    _PRE_COMMIT_JOB = "pre-commit"
    _VALIDATOR_JOB = "validator"
    _EVIDENCE_JOB = "evidence"
    _SPLIT_GATE_JOB = "split-gate"
    _DISCOVER_JOB = "discover-go-modules"
    _GO_MODULE_CHECKS_JOB = "go-module-checks"
    _WMS_JOB = "wms"
    _CI_SUCCESS_JOB = "ci-success"
    _FULLSEND_PIN_COMMAND = (
        "python3 scripts/lint.py --print-fullsend-pre-commit-version"
    )
    _LINT_TASK = "make -f ci/Makefile lint"
    _REHEARSAL_PYTHON = "$RUNNER_TEMP/gate-venv/bin/python3"
    _REHEARSAL_PRE_COMMIT = "$RUNNER_TEMP/gate-venv/bin/pre-commit"
    _PROFILE_CONDITION = (
        "needs.split-gate.outputs.profile == 'implementation' || "
        "github.ref == format('refs/heads/{0}', "
        "github.event.repository.default_branch)"
    )

    # The base exports the pre-commit job must wire (ADR-0005
    # Base-aware validation). The select step's id is free; the
    # source of each export is not. PRE_COMMIT_FROM_REF takes
    # exact_base with a merge_base fallback.
    _BASE_EXPORT_PATTERNS = (
        r"GITHUB_BASE_SHA: \$\{\{ steps\.\w+\.outputs\.merge_base \}\}",
        r"PROTOBOT_VALIDATOR_BASE: \$\{\{ steps\.\w+\.outputs\.exact_base \}\}",
        (
            r"PRE_COMMIT_FROM_REF: \$\{\{ steps\.\w+\.outputs\.exact_base"
            r" \|\| steps\.\w+\.outputs\.merge_base \}\}"
        ),
    )

    def setUp(self) -> None:
        workflow_path = checker.REPO_ROOT / ".github" / "workflows" / "ci-workflow.yaml"
        self.text = workflow_path.read_text(encoding="utf-8")
        rehearsal, remaining = _split_job(self.text, self._GATE_REHEARSAL_JOB)
        self.rehearsal_text = rehearsal
        # Joined commands: a direct run split across continuation
        # lines must not evade any contract assertion.
        self.rehearsal_commands = _run_commands_joined(rehearsal)
        self.commands = _run_commands_joined(remaining)

    def _rehearsal_steps(self) -> list[list[str]]:
        """Return the joined ``run:`` steps of the rehearsal job."""
        return [
            _join_continuations(group)
            for group in _run_commands_by_step(self.rehearsal_text)
        ]

    def _step_text(self, job_id: str, step_name: str) -> str:
        """Return the job text from *step_name* to the end of the job."""
        job_text = _split_job(self.text, job_id)[0]
        marker = f"name: {step_name}"
        return job_text[job_text.index(marker) :]

    def test_no_workflow_invokes_pre_commit_run_directly(self) -> None:
        # No job in any workflow may invoke pre-commit run directly.
        # The rehearsal script owns the only two runs, so the gate
        # configuration can never be exercised by a second code path
        # that skips the environment guards.
        workflows = checker.REPO_ROOT / ".github" / "workflows"
        offenders = []
        for path in sorted(workflows.iterdir()):
            if path.suffix not in (".yaml", ".yml"):
                continue
            text = path.read_text(encoding="utf-8")
            for command in _direct_run_commands(text):
                offenders.append(f"{path.name}: {command}")
        self.assertEqual([], offenders)

    def test_line_continued_direct_run_is_reported(self) -> None:
        # Regression test: a direct run split across continuation
        # lines used to evade the per-line check. The contract check
        # joins continuations, so the sneaky step is reported.
        workflow = (
            "jobs:\n"
            "  pre-commit:\n"
            "    steps:\n"
            "      - name: Sneaky step\n"
            "        run: |\n"
            "          pre-commit \\\n"
            "          run -a\n"
            "  gate-rehearsal:\n"
            "    steps:\n"
            "      - run: python3 scripts/rehearse_gate.py\n"
        )
        self.assertEqual(["pre-commit run -a"], _direct_run_commands(workflow))

    def test_folded_block_direct_run_is_reported(self) -> None:
        # Regression test: a YAML folded scalar (`run: >`) joins its
        # lines into one command, so a direct run split across them
        # must be reported like a backslash continuation.
        workflow = (
            "jobs:\n"
            "  pre-commit:\n"
            "    steps:\n"
            "      - name: Folded step\n"
            "        run: >\n"
            "          pre-commit\n"
            "          run -a\n"
            "  gate-rehearsal:\n"
            "    steps:\n"
            "      - run: python3 scripts/rehearse_gate.py\n"
        )
        self.assertEqual(["pre-commit run -a"], _direct_run_commands(workflow))

    def test_unnamed_step_direct_run_is_reported(self) -> None:
        # Regression test: GitHub also allows `- run:` steps with no
        # name. A direct run added that way must still be reported.
        workflow = (
            "jobs:\n"
            "  gate-rehearsal:\n"
            "    steps:\n"
            "      - run: python3 scripts/rehearse_gate.py\n"
            "      - run: pre-commit run --all-files\n"
        )
        self.assertEqual(["pre-commit run --all-files"], _direct_run_commands(workflow))

    def test_two_invocations_on_one_line_are_counted_separately(self) -> None:
        # Regression test: one line can hold several direct
        # invocations, and each one is reported.
        workflow = (
            "jobs:\n"
            "  gate-rehearsal:\n"
            "    steps:\n"
            "      - name: Rehearse the gate\n"
            "        run: |\n"
            "          pre-commit run -a; pre-commit run -a\n"
        )
        direct_runs = _direct_run_commands(workflow)
        self.assertEqual(1, len(direct_runs))
        self.assertEqual(2, len(_direct_run_invocations(direct_runs)))

    def test_gate_rehearsal_invokes_the_ci_task_once(self) -> None:
        # The job delegates the invariant check and the rehearsal to
        # one ci/ task step, so the workflow cannot drift from the
        # command developers run locally.
        invocations = _make_task_invocations(self.rehearsal_commands, "rehearse-gate")
        self.assertEqual(1, len(invocations), invocations)

    def test_gate_rehearsal_passes_the_gate_tool_paths(self) -> None:
        arguments = _make_task_invocations(self.rehearsal_commands, "rehearse-gate")[0]
        self.assertIn(f"GATE_PYTHON={self._REHEARSAL_PYTHON}", arguments)
        self.assertIn(f"GATE_PRE_COMMIT={self._REHEARSAL_PRE_COMMIT}", arguments)

    def test_gate_rehearsal_has_one_rehearsal_run_step(self) -> None:
        # Exactly one `run:` step in gate-rehearsal invokes the ci/
        # rehearsal task. The job's other steps install the pinned
        # pre-commit; that step does not run the gate.
        rehearsal_steps = [
            step
            for step in self._rehearsal_steps()
            if _make_task_invocations(step, "rehearse-gate")
        ]
        self.assertEqual(1, len(rehearsal_steps))

    def test_a_command_that_only_echoes_the_task_does_not_satisfy(self) -> None:
        # A `run:` command that merely prints the task name is not a
        # rehearsal invocation: the make executable and its arguments
        # must be command arguments.
        workflow = (
            "jobs:\n"
            "  gate-rehearsal:\n"
            "    steps:\n"
            "      - name: Print the task\n"
            "        run: echo make -f ci/Makefile rehearse-gate\n"
        )
        job, _rest = _split_job(workflow, self._GATE_REHEARSAL_JOB)
        self.assertEqual(
            [],
            _make_task_invocations(_run_commands_joined(job), "rehearse-gate"),
        )

    def test_gate_rehearsal_does_not_read_the_ci_configuration(self) -> None:
        # Merge skew: the rehearsal must pass when
        # .github/pre-commit-ci.yaml is absent, so it never names it.
        self.assertNotIn(".github/pre-commit-ci.yaml", self.rehearsal_text)

    def test_gate_rehearsal_runs_on_a_matrix_of_both_images(self) -> None:
        # ADR-0005 Decision item 3: the same rehearsal runs on
        # ubuntu-24.04 (the Fullsend runner image) and ubuntu-latest.
        # The job uses ${{ matrix.os }}, so the images are asserted
        # under the matrix section, not in a runs-on line.
        self.assertIn("matrix:", self.rehearsal_text)
        matrix_start = self.rehearsal_text.index("matrix:")
        for image in ("ubuntu-24.04", "ubuntu-latest"):
            with self.subTest(image=image):
                self.assertIn(image, self.rehearsal_text)
                self.assertGreater(self.rehearsal_text.index(image), matrix_start)

    def test_gate_rehearsal_installs_the_fullsend_pre_commit_version(self) -> None:
        # The Fullsend pin, not the wrapper pin: the rehearsal proves
        # the gate on the version the sandbox runs. scripts/lint.py
        # owns both pins; the rehearsal reads the Fullsend pin through
        # --print-fullsend-pre-commit-version.
        self.assertTrue(
            any(
                self._FULLSEND_PIN_COMMAND in command
                for command in self.rehearsal_commands
            )
        )

    def test_pre_commit_job_sets_up_go_before_installing_pre_commit(self) -> None:
        # ADR-0005 Decision item 5: scripts/lint.py runs the Go hooks
        # through the CI configuration, so the pre-commit job needs
        # the Go toolchain before pre-commit itself is installed.
        job_text = _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        self.assertIn("actions/setup-go@", job_text)
        self.assertIn("go-version-file: validator/go.mod", job_text)
        self.assertLess(
            job_text.index("actions/setup-go@"),
            job_text.index("Install pre-commit"),
        )

    def test_pre_commit_job_checkout_fetches_the_full_history(self) -> None:
        # ADR-0005 cutover step 8: the job resolves a comparison
        # base, so the checkout must hold enough history to contain
        # the base commit.
        job_text = _without_yaml_comments(
            _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        )
        self.assertIn("fetch-depth: 0", job_text)
        self.assertLess(
            job_text.index("actions/checkout@"),
            job_text.index("fetch-depth: 0"),
        )

    def test_pre_commit_job_installs_pyyaml_and_jsonschema_before_lint(self) -> None:
        # ADR-0005 cutover step 7: the CI configuration's
        # language: system hooks import PyYAML and jsonschema without
        # declaring the dependency, so the job installs both pins for
        # python3 (venv or equivalent) before scripts/lint.py runs.
        commands = _job_commands(self.text, self._PRE_COMMIT_JOB)
        lint_at = commands.index(self._LINT_TASK)
        for pin in ("pyyaml==6.0.3", "jsonschema==4.25.1"):
            with self.subTest(pin=pin):
                install_at = [
                    index for index, command in enumerate(commands) if pin in command
                ]
                self.assertTrue(install_at, f"no command installs {pin}")
                self.assertLess(min(install_at), lint_at)

    def test_pre_commit_job_exports_github_token_to_the_lint_step(self) -> None:
        # ADR-0005 Accepted risk: GH_TOKEN lets zizmor run its online
        # audits at merge time; without the token 5 audits skip even
        # in online mode. A job-level env block and the lint step's
        # own env both satisfy the export.
        job_text = _without_yaml_comments(
            _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        )
        self.assertIn("GH_TOKEN: ${{ github.token }}", job_text)

    def test_pre_commit_job_selects_the_comparison_base(self) -> None:
        # ADR-0005 cutover step 9: the job binds the event inputs to
        # scripts/select_comparison_base.py, which fails
        # closed when the event requires a base git cannot provide,
        # before the lint step consumes the exports.
        commands = _job_commands(self.text, self._PRE_COMMIT_JOB)
        self.assertIn("python3 scripts/select_comparison_base.py", commands)
        self.assertLess(
            commands.index("python3 scripts/select_comparison_base.py"),
            commands.index(self._LINT_TASK),
        )
        job_text = _without_yaml_comments(
            _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        )
        for binding in (
            "DEFAULT_BRANCH:",
            "PULL_REQUEST_BASE_SHA:",
            "MERGE_GROUP_BASE_SHA:",
            "PUSH_BEFORE_SHA:",
            "WORKFLOW_DISPATCH_BASE_SHA:",
        ):
            with self.subTest(binding=binding):
                self.assertIn(binding, job_text)

    def test_pre_commit_job_exports_the_comparison_base(self) -> None:
        # ADR-0005 Base-aware validation: GITHUB_BASE_SHA comes from
        # merge_base, PROTOBOT_VALIDATOR_BASE from exact_base, and
        # PRE_COMMIT_FROM_REF from exact_base with a merge_base fallback.
        job_text = _without_yaml_comments(
            _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        )
        for pattern in self._BASE_EXPORT_PATTERNS:
            with self.subTest(pattern=pattern):
                self.assertRegex(job_text, pattern)

    def test_lint_step_forwards_push_before_sha(self) -> None:
        # The baseline ratchet fails closed in CI when no event base
        # resolves. On a default-branch push the merge base is empty,
        # so the ratchet resolves the base from push.before, which is
        # only visible to the ratchet when this step forwards it.
        workflow = yaml.safe_load(self.text)
        steps = workflow["jobs"][self._PRE_COMMIT_JOB]["steps"]
        matches = [
            step for step in steps if step.get("name") == "Run pre-commit checks"
        ]
        self.assertEqual(1, len(matches), "expected one Run pre-commit checks step")
        self.assertEqual(
            "${{ github.event.before }}",
            matches[0]["env"]["PUSH_BEFORE_SHA"],
        )

    def test_pre_commit_job_cache_key_hashes_both_configurations(self) -> None:
        # The job runs scripts/lint.py over both configurations, so the
        # hook cache key must hash each configuration file: a change to
        # either one must miss the cache instead of restoring hook
        # environments built for the earlier revision.
        job_text = _without_yaml_comments(
            _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        )
        key_lines = [
            line
            for line in job_text.splitlines()
            if line.lstrip().startswith("key:") and "pre-commit|" in line
        ]
        # Issue #1280 added a separate actions/cache for the compiled
        # Bash 3.2 prefix, so the job holds more than one cache key.
        # The hook cache key remains unique among keys that carry the
        # pre-commit| prefix.
        self.assertEqual(
            1, len(key_lines), "the job must hold exactly one hook cache key"
        )
        key = key_lines[0]
        self.assertIn("pre-commit|", key)
        self.assertIn("hashFiles(", key)
        for configuration in (
            ".pre-commit-config.yaml",
            ".github/pre-commit-ci.yaml",
        ):
            with self.subTest(configuration=configuration):
                self.assertIn(configuration, key)

    def test_pre_commit_job_restores_bash32_cache_with_recipe_version(self) -> None:
        # Issue #1280: the cache step must run before the install, key
        # on the runner OS, the build recipe version, and the pinned
        # tarball checksum, and cache the compiled prefix only.
        job_text = _without_yaml_comments(
            _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        )
        self.assertIn("id: bash32-cache", job_text)
        self.assertIn("id: bash32-verify", job_text)
        self.assertLess(
            job_text.index("id: bash32-cache"),
            job_text.index("Install Bash 3.2"),
        )
        self.assertLess(
            job_text.index("id: bash32-verify"),
            job_text.index("Install Bash 3.2"),
        )
        key_lines = [
            line
            for line in job_text.splitlines()
            if line.lstrip().startswith("key:") and "bash-3.2.57" in line
        ]
        self.assertEqual(1, len(key_lines), "the job must hold one bash32 cache key")
        key = key_lines[0]
        self.assertIn("${{ runner.os }}", key)
        self.assertIn("BASH_3_2_BUILD_RECIPE", key)
        # The key embeds the pinned binary hash so a refreshed pin
        # abandons stale keys (self-healing after toolchain rotation).
        self.assertIn("BASH_3_2_57_BIN_SHA256", key)
        self.assertIn("BASH_3_2_57_SHA256", key)
        # The recipe version must be declared so the cache can be busted
        # without changing the tarball: a future configure/CFLAGS change
        # bumps it instead of silently serving stale binaries.
        self.assertIn("BASH_3_2_BUILD_RECIPE:", job_text)
        self.assertIn("path: ${{ runner.temp }}/bash32", job_text)

    def test_pre_commit_job_verifies_bash32_cache_before_install(self) -> None:
        # Issue #1280: a cache hit restores a prebuilt binary that
        # bypasses the tarball SHA256 check, so the restored binary must
        # be authenticated against BASH_3_2_57_BIN_SHA256 (pinned in the
        # job env, never against anything inside the cache) before use;
        # on mismatch the cache is discarded and Bash 3.2 is rebuilt
        # from the checksum-verified source.
        job_text = _without_yaml_comments(
            _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        )
        self.assertIn("BASH_3_2_57_BIN_SHA256:", job_text)
        # The authenticating comparison pins the env constant, never a
        # manifest stored in the cache entry itself.
        pin_check = (
            'echo "${BASH_3_2_57_BIN_SHA256}  $RUNNER_TEMP/bash32/bin/bash"'
            " | sha256sum -c -"
        )
        self.assertIn(pin_check, job_text)
        self.assertNotIn(".sha256-manifest", job_text)
        install_start = job_text.index("Install Bash 3.2")
        verify_start = job_text.index("Verify Bash 3.2 cache integrity")
        self.assertLess(verify_start, install_start)
        install_if = next(
            line
            for line in job_text[install_start:].splitlines()
            if line.lstrip().startswith("if:")
        )
        # The exact expression is pinned: the || is load-bearing, because
        # bash32-verify is skipped on a cache miss and verified is empty,
        # so the cache-hit clause alone must allow the install to run.
        self.assertEqual(
            "if: steps.bash32-cache.outputs.cache-hit != 'true'"
            " || steps.bash32-verify.outputs.verified == 'false'",
            install_if.strip(),
        )
        # The verify step discards a mismatched cache before rebuilding,
        # with a visible warning instead of a silent repeated rebuild.
        self.assertIn('rm -rf "$RUNNER_TEMP/bash32"', job_text)
        self.assertIn("::warning::", job_text)

    def test_pre_commit_job_bash32_download_falls_back_in_order(self) -> None:
        # Issue #1280: the download falls back from ftp.gnu.org to the
        # GNU mirror redirector to the independent static kernel.org
        # mirror, and every curl invocation carries the hardening flags.
        job_text = _without_yaml_comments(
            _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        )
        primary = "https://ftp.gnu.org/gnu/bash/bash-3.2.57.tar.gz"
        redirector = "https://ftpmirror.gnu.org/bash/bash-3.2.57.tar.gz"
        static = "https://mirrors.kernel.org/gnu/bash/bash-3.2.57.tar.gz"
        for url in (primary, redirector, static):
            with self.subTest(url=url):
                self.assertIn(url, job_text)
        self.assertLess(job_text.index(primary), job_text.index(redirector))
        self.assertLess(job_text.index(redirector), job_text.index(static))
        for flag in (
            "--connect-timeout 10",
            "--retry 3",
            "--retry-delay 2",
            "--retry-connrefused",
            "--retry-all-errors",
            "--proto '=https'",
            "--proto-redir '=https'",
            "--max-redirs 3",
        ):
            with self.subTest(flag=flag):
                self.assertIn(flag, job_text)
        # The archive is checksum-gated regardless of the source used.
        self.assertIn(
            'echo "${BASH_3_2_57_SHA256}  $archive" | sha256sum -c -', job_text
        )
        # The hardening flags reach every mirror invocation through the
        # shared CURL_OPTS array: the definition plus exactly three
        # uses, one per mirror, tied to the mirror URL on the line.
        self.assertIn("CURL_OPTS=(-sSfL ", job_text)
        self.assertEqual(job_text.count('"${CURL_OPTS[@]}"'), 3)
        for url in (primary, redirector, static):
            with self.subTest(invocation_url=url):
                invocation = next(line for line in job_text.splitlines() if url in line)
                self.assertIn('"${CURL_OPTS[@]}"', invocation)

    def test_pre_commit_job_links_bash32_after_install_or_cache_hit(self) -> None:
        # Issue #1280: the Link Bash 3.2 step runs unconditionally so the
        # symlink and version check hold on cache hits and fresh builds.
        job_text = _without_yaml_comments(
            _split_job(self.text, self._PRE_COMMIT_JOB)[0]
        )
        install_start = job_text.index("Install Bash 3.2")
        link_start = job_text.index("Link Bash 3.2")
        self.assertLess(install_start, link_start)
        link_step = job_text[link_start:]
        self.assertIn(
            'sudo ln -sf "$RUNNER_TEMP/bash32/bin/bash" /usr/local/bin/bash3.2',
            link_step,
        )
        self.assertIn("bash3.2 --version", link_step)

    def test_ci_success_needs_gate_rehearsal_and_split_gate(self) -> None:
        job_text = _split_job(self.text, self._CI_SUCCESS_JOB)[0]
        self.assertIn("- gate-rehearsal", job_text)
        self.assertIn("- split-gate", job_text)
        self.assertLess(
            job_text.index("needs:"),
            job_text.index("- gate-rehearsal"),
        )
        self.assertLess(
            job_text.index("needs:"),
            job_text.index("- split-gate"),
        )

    def test_run_step_invokes_the_ci_lint_task(self) -> None:
        # Scoped to the pre-commit job: a lint task in another job must
        # not satisfy this contract.
        invocations = _make_task_invocations(
            _job_commands(self.text, self._PRE_COMMIT_JOB), "lint"
        )
        self.assertEqual(1, len(invocations), invocations)

    def test_lint_task_in_another_job_does_not_satisfy_the_contract(self) -> None:
        # Only the pre-commit job is checked, so the lint task in a
        # different job cannot satisfy the contract above.
        workflow = (
            "jobs:\n"
            "  other:\n"
            "    steps:\n"
            "      - name: Run the lint task\n"
            "        run: make -f ci/Makefile lint\n"
            "  pre-commit:\n"
            "    steps:\n"
            "      - name: Not the lint task\n"
            "        run: echo no lint task here\n"
        )
        self.assertNotIn(
            self._LINT_TASK,
            _job_commands(workflow, self._PRE_COMMIT_JOB),
        )

    def test_install_step_pins_the_wrapper_version(self) -> None:
        self.assertIn(
            'version="$(python3 scripts/lint.py --print-pre-commit-version)"',
            self.commands,
        )
        self.assertIn('uv tool install "pre-commit==${version}"', self.commands)

    def test_pre_commit_gc_step_is_present(self) -> None:
        self.assertIn("pre-commit gc", self.commands)

    def test_validator_job_invokes_the_ci_validate_task(self) -> None:
        invocations = _make_task_invocations(
            _job_commands(self.text, self._VALIDATOR_JOB), "validate"
        )
        self.assertEqual(1, len(invocations), invocations)

    def test_evidence_job_invokes_the_ci_evidence_task(self) -> None:
        invocations = _make_task_invocations(
            _job_commands(self.text, self._EVIDENCE_JOB), "evidence"
        )
        self.assertEqual(1, len(invocations), invocations)

    def test_split_gate_job_invokes_the_ci_profile_task(self) -> None:
        invocations = _make_task_invocations(
            _job_commands(self.text, self._SPLIT_GATE_JOB), "profile"
        )
        self.assertEqual(1, len(invocations), invocations)

    def test_split_gate_job_binds_the_comparison_base(self) -> None:
        job_text = _without_yaml_comments(
            _split_job(self.text, self._SPLIT_GATE_JOB)[0]
        )
        self.assertRegex(
            job_text,
            r"PROTOBOT_SPLIT_GATE_BASE: \$\{\{ steps\.base\.outputs\."
            r"exact_base \|\| steps\.base\.outputs\.merge_base \}\}",
        )

    def test_discover_go_modules_invokes_the_ci_discover_task(self) -> None:
        invocations = _make_task_invocations(
            _job_commands(self.text, self._DISCOVER_JOB), "discover"
        )
        self.assertEqual(1, len(invocations), invocations)

    def test_go_module_checks_invokes_the_ci_go_module_task(self) -> None:
        invocations = _make_task_invocations(
            _job_commands(self.text, self._GO_MODULE_CHECKS_JOB), "go-module"
        )
        self.assertEqual(1, len(invocations), invocations)

    def test_go_module_checks_no_longer_uses_the_composite_action(self) -> None:
        job_text = _split_job(self.text, self._GO_MODULE_CHECKS_JOB)[0]
        self.assertNotIn("./.github/actions/check-go-module", job_text)

    def test_implementation_jobs_carry_the_profile_condition(self) -> None:
        jobs = yaml.safe_load(self.text)["jobs"]
        for job in (
            self._DISCOVER_JOB,
            self._EVIDENCE_JOB,
        ):
            with self.subTest(job=job):
                self.assertIn(self._PROFILE_CONDITION, jobs[job]["if"])

    def test_evidence_if_matches_discover_go_modules(self) -> None:
        jobs = yaml.safe_load(self.text)["jobs"]
        self.assertEqual(
            jobs[self._DISCOVER_JOB]["if"],
            jobs[self._EVIDENCE_JOB]["if"],
        )

    def test_go_module_checks_runs_when_discovery_succeeds(self) -> None:
        # Discovery applies the profile, default-branch, tag, and
        # new-branch policy. This job only depends on discovery.
        job_text = _split_job(self.text, self._GO_MODULE_CHECKS_JOB)[0]
        if_lines = [
            line.strip()
            for line in job_text.splitlines()
            if line.strip().startswith("if:")
        ]
        self.assertEqual(
            [
                "if: ${{ !cancelled() && needs.discover-go-modules.result == 'success' }}"
            ],
            if_lines,
        )

    def test_always_running_jobs_have_no_profile_condition(self) -> None:
        for job in (
            self._PRE_COMMIT_JOB,
            self._VALIDATOR_JOB,
            self._SPLIT_GATE_JOB,
            self._GATE_REHEARSAL_JOB,
            self._WMS_JOB,
        ):
            with self.subTest(job=job):
                job_text = _split_job(self.text, job)[0]
                self.assertNotIn("needs.split-gate.outputs.profile", job_text)

    def test_ci_success_invokes_the_ci_aggregate_task(self) -> None:
        invocations = _make_task_invocations(
            _job_commands(self.text, self._CI_SUCCESS_JOB), "aggregate"
        )
        self.assertEqual(1, len(invocations), invocations)

    def test_ci_success_passes_the_aggregate_inputs(self) -> None:
        job_text = _without_yaml_comments(
            _split_job(self.text, self._CI_SUCCESS_JOB)[0]
        )
        for binding in (
            "PROFILE: ${{ needs.split-gate.outputs.profile }}",
            "REF: ${{ github.ref }}",
            "DEFAULT_BRANCH: ${{ github.event.repository.default_branch }}",
            "EVENT_NAME: ${{ github.event_name }}",
            "BEFORE: ${{ github.event.before }}",
            "NEEDS_JSON: ${{ toJSON(needs) }}",
        ):
            with self.subTest(binding=binding):
                self.assertIn(binding, job_text)

    def test_evidence_upload_keeps_if_always(self) -> None:
        # The upload step is the last step in the evidence job, so the
        # text from its name to the end of the job is scoped correctly.
        step_text = self._step_text(self._EVIDENCE_JOB, "Upload evidence report")
        self.assertIn("if: always()", step_text)


class GateInvariantContractTests(unittest.TestCase):
    """Verify that the repository gate configuration satisfies ADR-0005.

    ``test-lint-wrapper`` already runs on every ``scripts/*.py`` change
    (its hook-level ``files:`` trigger in ``.pre-commit-config.yaml`` is
    ``^(scripts/[^/]+\\.py|...)$``). Before this test class existed,
    ADR-0005 gate invariant checks ran only in CI -- via the
    ``test-check-gate-invariant`` hook (triggered by changes to
    ``.pre-commit-config.yaml`` or
    ``scripts/(check_gate_invariant|test_check_gate_invariant)\\.py``,
    see ``.github/pre-commit-ci.yaml``; an active caller of
    ``check_gate_invariant.check_config``), and via the
    ``gate-rehearsal`` CI job -- or locally via
    ``scripts/rehearse_gate.py`` (which calls
    ``check_gate_invariant.main()``, not ``check_config``, and which is
    only mandated when editing ``.pre-commit-config.yaml``). Issue
    #881: PR #860 added an undeclared third-party import to a
    ``language: system`` entry script, and that violation stayed
    invisible to ``pre-commit run --files`` because an ordinary
    ``scripts/*.py`` diff only ran ``test-lint-wrapper``, which never
    called ``check_gate_invariant`` at all. Invoking
    ``check_gate_invariant.check_config(checker.CONFIG_PATH)`` directly
    here closes that gap: any ``scripts/*.py`` change now validates the
    gate invariant locally before commit, with no dependency on which
    script changed.
    """

    def test_repository_gate_configuration_satisfies_invariant(self) -> None:
        report = check_gate_invariant.check_config(checker.CONFIG_PATH)
        self.assertEqual(
            [],
            report.diagnostics,
            f"Gate invariant diagnostics in {checker.CONFIG_PATH}: "
            f"{report.diagnostics}",
        )

    def test_gate_invariant_contract_docstring_has_accurate_callers(self) -> None:
        # Issue #904: the docstring previously misattributed
        # check_gate_invariant.check_config's only caller to
        # scripts/rehearse_gate.py (which calls main(), not
        # check_config()) and misattributed the .github/pre-commit-ci.yaml
        # trigger to rehearse_gate.py rather than the
        # test-check-gate-invariant hook.
        doc = GateInvariantContractTests.__doc__ or ""
        # Built with "+" (not adjacent-literal concatenation) so
        # ruff-format cannot fold this back into the stale phrase
        # this assertion checks for.
        stale_phrase = "the only " + "caller"
        self.assertNotIn(stale_phrase, doc)
        self.assertIn("check_gate_invariant", doc)


class CheckScriptCliCompatibilityTests(unittest.TestCase):
    """Verify scripts/check_*.py scripts tolerate direct CLI invocation.

    scripts/lint.py wraps ``pre-commit run``, which honors each
    hook's ``pass_filenames: false`` setting in
    .pre-commit-config.yaml and .github/pre-commit-ci.yaml.
    Developers, CI workflows, and subagents also invoke these
    scripts directly with filenames
    (``python3 scripts/check_<name>.py <files>...``), so every check
    script must accept positional file arguments without an argparse
    error rather than fail with exit code 2.

    Seven of the ten scripts/check_*.py scripts discovered here do
    not run inside the .pre-commit-config.yaml gate:
    check_adr_amendments.py, check_baseline_ratchet.py,
    check_gofmt.py, check_govet.py, check_portable_null_device.py,
    and check_spec_validator.py are
    CI-only, configured in .github/pre-commit-ci.yaml, and
    check_gate_invariant.py runs directly in the gate-rehearsal job
    in .github/workflows/ci-workflow.yaml rather than through either
    pre-commit configuration. All seven remain subject to direct
    invocation and so are covered here regardless of gate
    membership.
    """

    def _check_scripts(self) -> list[Path]:
        scripts_dir = Path(__file__).resolve().parent
        check_scripts = sorted(scripts_dir.glob("check_*.py"))
        self.assertTrue(
            check_scripts, "expected to find check_*.py scripts in scripts/"
        )
        return check_scripts

    @staticmethod
    def _run(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), *args],
            check=False,
            capture_output=True,
            text=True,
        )

    def test_check_scripts_support_help(self) -> None:
        for script in self._check_scripts():
            with self.subTest(script=script.name):
                result = self._run(script, "--help")
                self.assertEqual(
                    result.returncode,
                    0,
                    f"{script.name} failed on --help with code "
                    f"{result.returncode}:\n{result.stderr}",
                )

    def test_check_scripts_accept_positional_file_arguments(self) -> None:
        # Only the exit code is asserted: a script may still exit 1
        # for its own reasons (e.g. a dummy file fails a real check).
        # Exit code 2 is argparse's "unrecognized arguments" failure,
        # which is what this test guards against. A non-Go dummy name
        # is used so checkers that process Go source do not fail on it.
        for script in self._check_scripts():
            with self.subTest(script=script.name):
                result = self._run(script, "dummy_file.txt")
                self.assertNotEqual(
                    result.returncode,
                    2,
                    f"{script.name} rejected a positional file argument "
                    f"with exit code 2:\n{result.stderr}",
                )
                self.assertNotIn(
                    "unrecognized arguments",
                    result.stderr.lower(),
                    f"{script.name} reported unrecognized arguments "
                    f"in stderr:\n{result.stderr}",
                )

    def test_check_scripts_reject_unknown_flags(self) -> None:
        for script in self._check_scripts():
            with self.subTest(script=script.name):
                result = self._run(script, "--bogus-flag")
                self.assertEqual(
                    result.returncode,
                    2,
                    f"{script.name} unexpectedly tolerated --bogus-flag "
                    f"with code {result.returncode}:\n{result.stderr}",
                )
                self.assertIn(
                    "unrecognized arguments",
                    result.stderr.lower(),
                    f"{script.name} did not report unrecognized arguments "
                    f"in stderr:\n{result.stderr}",
                )


# Shell interpreters that may be absent from the gate rehearsal's
# minimal PATH; a gate script or test must resolve one through
# scripts/host_tool.py rather than naming it bare in a subprocess argv
# list (issue #672).
_BARE_SHELL_INTERPRETERS = frozenset({"bash", "sh", "zsh", "ksh", "dash"})

# Host utilities that may be absent from the gate rehearsal's minimal
# PATH (ADR-0005's MINIMAL_PATH_TOOLS); a gate script or test must
# resolve one through scripts/host_tool.py or invoke it through
# sys.executable rather than naming it bare in a subprocess argv list
# (issue #711).
_BARE_HOST_UTILITIES = frozenset(
    {
        "sleep",
        "cat",
        "grep",
        "sed",
        "awk",
        "head",
        "tail",
        "curl",
        "wget",
        "kill",
        "timeout",
        "ls",
    }
)

_SUBPROCESS_CALL_METHODS = frozenset(
    {"run", "call", "check_call", "check_output", "Popen"}
)

# scripts/host_tool.py is what every other gate script must route
# through, and its tests patch shutil.which/os.path.isfile rather than
# naming a bare interpreter in a subprocess argv list; both are
# excluded from the scan below.
_BARE_SUBPROCESS_SCAN_EXCLUDED_MODULES = frozenset(
    {"host_tool.py", "test_host_tool.py"}
)

# Built via runtime concatenation (not adjacent string literals, which
# the parser folds into one ast.Constant) so neither half parses as
# valid Python on its own: self-scanning this file never finds a
# single string constant whose content is the complete fixture
# source, so the scanners below need no test_lint.py-specific
# exemption for it.
_POSITIVE_HOST_UTILITY_FIXTURE_SOURCE = (
    "import subprocess\nsubprocess.Popen(['sleep', '30']" + ")\n"
)


def _collect_subprocess_aliases(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Return (module_aliases, func_aliases) for subprocess calls in *tree*.

    Collects module-level aliases from ``import subprocess [as X]`` and
    direct execution function imports from ``from subprocess import run [as R]``.
    """
    module_aliases: set[str] = {"subprocess"}
    func_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "subprocess":
                    module_aliases.add(alias.asname or "subprocess")
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            for alias in node.names:
                if alias.name == "*":
                    func_aliases.update(_SUBPROCESS_CALL_METHODS)
                elif alias.name in _SUBPROCESS_CALL_METHODS:
                    func_aliases.add(alias.asname or alias.name)
    return module_aliases, func_aliases


def _is_subprocess_call(
    node: ast.Call, module_aliases: set[str], func_aliases: set[str]
) -> bool:
    """Return True when *node* calls a subprocess execution function."""
    func = node.func
    if (
        isinstance(func, ast.Attribute)
        and func.attr in _SUBPROCESS_CALL_METHODS
        and isinstance(func.value, ast.Name)
        and func.value.id in module_aliases
    ):
        return True
    return bool(isinstance(func, ast.Name) and func.id in func_aliases)


def _subprocess_argv_node(node: ast.Call) -> ast.expr | None:
    """Return the AST node holding *node*'s argv list/tuple, if any."""
    if node.args:
        return node.args[0]
    for keyword in node.keywords:
        if keyword.arg == "args":
            return keyword.value
    return None


def _bare_argv_program_violations(
    tree: ast.AST,
    path: Path,
    programs: frozenset[str],
    message_template: str,
    lineno: int | None = None,
) -> list[str]:
    """Scan *tree* for subprocess calls invoking a bare program from *programs*.

    When *lineno* is provided, it overrides the reported line number (used
    when inspecting a nested tree parsed from a string literal at that line).
    """
    module_aliases, func_aliases = _collect_subprocess_aliases(tree)
    violations = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_subprocess_call(
            node, module_aliases, func_aliases
        ):
            continue
        argv = _subprocess_argv_node(node)
        if not isinstance(argv, (ast.List, ast.Tuple)) or not argv.elts:
            continue
        first = argv.elts[0]
        if (
            isinstance(first, ast.Constant)
            and isinstance(first.value, str)
            and first.value in programs
        ):
            line = lineno if lineno is not None else node.lineno
            msg = message_template.format(program=first.value)
            violations.append(f"{path}:{line}: {msg}")
    return violations


def _try_parse_python_body(body: str) -> ast.AST | None:
    """Parse *body* as a standalone Python module, retrying dedented.

    Returns ``None`` when *body* does not parse either as given or
    after ``textwrap.dedent``, so a candidate nested body that is not
    actually Python source (or that is dynamically constructed at run
    time) is silently skipped rather than raising.
    """
    for candidate in (body, textwrap.dedent(body)):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return ast.parse(candidate)
        except (SyntaxError, ValueError):
            continue
    return None


def _iter_string_bodies(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """Yield ``(lineno, body)`` for each static string/f-string candidate in *tree*.

    Walks *tree* once, reconstructing the text of each f-string
    (``ast.JoinedStr``, substituting a placeholder identifier for each
    formatted expression) and yielding it alongside its line number,
    then doing the same for each standalone string constant. A string
    constant that is itself one of an f-string's formatted parts is
    skipped there, since CPython's ``ast.walk`` visits in
    breadth-first order (visiting a ``JoinedStr`` node before the child
    constants nested inside it), so this single pass can record those
    child ids before it would otherwise revisit them as top-level
    constants.
    """
    child_string_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for v in node.values:
                child_string_ids.add(id(v))
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    parts.append(v.value)
                elif isinstance(v, ast.FormattedValue):
                    parts.append("_placeholder")
            yield node.lineno, "".join(parts)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in child_string_ids
        ):
            yield node.lineno, node.value


def _nested_body_violations(
    tree: ast.AST,
    path: Path,
    programs: frozenset[str],
    message_template: str,
) -> list[str]:
    """Scan *tree* for static string/f-string bodies invoking a bare *programs* call.

    Inspects static string and f-string bodies (such as generated test
    wrapper scripts) by parsing each candidate from ``_iter_string_bodies``
    as its own Python source and re-running the direct-call scan over it.
    This catches the issue #701 failure mode: a wrapper script's source
    embedded as a string literal rather than invoked directly. A body
    nested inside another string body, or constructed dynamically at run
    time, can still escape the scan.
    """
    violations: list[str] = []

    for lineno, body in _iter_string_bodies(tree):
        nested_tree = _try_parse_python_body(body)
        if nested_tree is None:
            continue

        violations.extend(
            _bare_argv_program_violations(
                nested_tree, path, programs, message_template, lineno=lineno
            )
        )

    return violations


def _bare_shell_interpreter_violations(path: Path) -> list[str]:
    """Return one description per bare-shell-interpreter subprocess call in *path*.

    A call such as ``subprocess.run(["bash", "-c", script])`` fails
    under the gate rehearsal's minimal PATH when bash is not on PATH,
    even though the host has one at a fixed location (issue #672).
    The scan inspects both direct subprocess call sites and static
    string and f-string bodies (such as generated test wrapper
    scripts), mirroring ``_bare_host_utility_violations``'s coverage of
    the issue #701 failure mode. Only a string literal naming one of
    ``_BARE_SHELL_INTERPRETERS`` as the first argv element is flagged;
    a resolved variable (for example the return value of
    ``scripts.host_tool.require_host_binary``) or ``sys.executable``
    is not a string literal and is never flagged.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return []

    message_template = (
        "subprocess call invokes bare {program!r} without resolving its "
        "path via scripts.host_tool.require_host_binary"
    )

    violations = _bare_argv_program_violations(
        tree, path, _BARE_SHELL_INTERPRETERS, message_template
    )
    violations.extend(
        _nested_body_violations(tree, path, _BARE_SHELL_INTERPRETERS, message_template)
    )
    return violations


def _bare_host_utility_violations(path: Path) -> list[str]:
    """Return one description per bare-host-utility subprocess call in *path*.

    A call such as ``subprocess.Popen(["sleep", "30"])`` fails under
    the gate rehearsal's minimal PATH, which holds none of
    ``_BARE_HOST_UTILITIES`` (issue #711). The scan inspects both
    direct subprocess call sites and static string and f-string bodies
    (such as generated test wrapper scripts, catching the issue #701
    failure mode). Only a string literal naming one of
    ``_BARE_HOST_UTILITIES`` as the first argv element is flagged;
    a resolved variable (for example the return value of
    ``scripts.host_tool.require_host_binary``) or ``sys.executable``
    is not a string literal and is never flagged.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return []

    host_utility_msg = (
        "subprocess call invokes bare utility {program!r} which is absent "
        "from minimal PATH; use sys.executable or "
        "scripts.host_tool.require_host_binary instead"
    )

    violations = _bare_argv_program_violations(
        tree, path, _BARE_HOST_UTILITIES, host_utility_msg
    )
    violations.extend(
        _nested_body_violations(tree, path, _BARE_HOST_UTILITIES, host_utility_msg)
    )
    return violations


class BareSubprocessInvocationTests(unittest.TestCase):
    """Gate scripts and their tests must resolve shell interpreters and host utilities first.

    scripts/host_tool.py exists because scripts/test_lint.py and
    scripts/test_select_comparison_base.py each called
    ``subprocess.run(["bash", ...])`` directly: a bare name the gate
    rehearsal's minimal PATH does not always provide (issue #672).
    This scan proves no file under scripts/ regresses to that
    pattern, mirroring ``CheckScriptCliCompatibilityTests``'s
    glob-based discovery (#543) but inspecting subprocess call sites
    with ``ast`` instead of invoking each script.

    The scan also catches bare host utilities (``sleep``, ``cat``,
    ``grep``, and the rest of ``_BARE_HOST_UTILITIES``) passed the
    same way or embedded in static string and f-string wrapper bodies:
    PR #701 added a test whose fake wrapper script spawned
    ``subprocess.Popen(['sleep', '30'])``, which passed local
    validation but failed gate rehearsal in CI because ``sleep`` is
    absent from the minimal PATH (issue #711). A body built at run time
    can still escape the scan. Both scanners share this nested
    string/f-string body pass (``_nested_body_violations``), so a bare
    shell interpreter embedded in a wrapper body is caught the same way.
    """

    def _scanned_scripts(self) -> list[Path]:
        scripts_dir = Path(__file__).resolve().parent
        scripts = [
            path
            for path in sorted(scripts_dir.glob("*.py"))
            if path.name not in _BARE_SUBPROCESS_SCAN_EXCLUDED_MODULES
        ]
        self.assertTrue(scripts, "expected to find *.py scripts in scripts/")
        return scripts

    def test_no_script_invokes_a_bare_shell_interpreter(self) -> None:
        violations = []
        for script in self._scanned_scripts():
            violations.extend(_bare_shell_interpreter_violations(script))
        self.assertEqual([], violations)

    def test_no_script_invokes_a_bare_host_utility(self) -> None:
        violations = []
        for script in self._scanned_scripts():
            violations.extend(_bare_host_utility_violations(script))
        self.assertEqual([], violations)

    def test_scan_detects_an_intentional_bare_bash_fixture(self) -> None:
        # Regression test for the scanner itself: an intentional bare
        # subprocess.run(["bash", ...]) in a fixture file must be
        # flagged, proving the detector catches the exact pattern this
        # consolidation removed from the real gate tests.
        #
        # Built via runtime concatenation, like
        # _POSITIVE_HOST_UTILITY_FIXTURE_SOURCE above, so this literal
        # is not itself a single ast.Constant containing a complete
        # bare-bash call: _bare_shell_interpreter_violations now also
        # scans nested string bodies, and this source file is one of
        # the scripts that scan covers.
        fixture_source = (
            "import subprocess\nsubprocess.run(['bash', '-c', 'echo hi']" + ")\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_bare_bash.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_shell_interpreter_violations(fixture)
        self.assertEqual(1, len(violations))
        self.assertIn("bash", violations[0])

    def test_scan_detects_aliased_module_subprocess_call(self) -> None:
        # See the comment above: split via "+" so this fixture is not
        # a single self-contained bare-bash call for the nested-body
        # scan to flag when it scans this file.
        fixture_source = (
            "import subprocess as sp\nsp.run(['bash', '-c', 'echo hi']" + ")\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_aliased_module.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_shell_interpreter_violations(fixture)
        self.assertEqual(1, len(violations))
        self.assertIn("bash", violations[0])

    def test_scan_detects_direct_import_subprocess_call(self) -> None:
        # See the comment on test_scan_detects_an_intentional_bare_bash_fixture.
        fixture_source = (
            "from subprocess import run\nrun(['bash', '-c', 'echo hi']" + ")\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_direct_import.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_shell_interpreter_violations(fixture)
        self.assertEqual(1, len(violations))
        self.assertIn("bash", violations[0])

    def test_scan_detects_aliased_direct_import_subprocess_call(self) -> None:
        # See the comment on test_scan_detects_an_intentional_bare_bash_fixture.
        fixture_source = (
            "from subprocess import run as sp_run\nsp_run(['bash', '-c', 'echo hi']"
            + ")\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_aliased_direct_import.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_shell_interpreter_violations(fixture)
        self.assertEqual(1, len(violations))
        self.assertIn("bash", violations[0])

    def test_scan_detects_bare_shell_interpreter_in_fake_wrapper_body(self) -> None:
        # Regression test for this issue: _bare_shell_interpreter_violations
        # previously only scanned direct subprocess call sites, unlike
        # _bare_host_utility_violations's second pass over string/f-string
        # wrapper bodies (#701 / #711). A fake wrapper script whose source
        # is embedded as a string argument must now also be caught.
        fixture_source = "_fake_wrapper(root, \"import subprocess\\nsubprocess.Popen(['bash', '-c', 'true'])\\n\")\n"
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_bash_wrapper.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_shell_interpreter_violations(fixture)
        self.assertEqual(1, len(violations))
        self.assertIn("bash", violations[0])

    def test_scan_allows_sys_executable(self) -> None:
        # sys.executable is a resolved interpreter path, not a bare
        # external binary name, and must never be flagged.
        fixture_source = (
            "import subprocess\n"
            "import sys\n"
            "subprocess.run([sys.executable, '-c', 'print(1)'])\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_sys_executable.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_shell_interpreter_violations(fixture)
        self.assertEqual([], violations)

    def test_scan_allows_a_resolved_variable(self) -> None:
        # After the host_tool consolidation, the real gate tests pass
        # a resolved variable (not a string literal) as the first
        # argv element; the scan must not flag it.
        fixture_source = (
            "import subprocess\n"
            "bash = require_host_binary('bash')\n"
            "subprocess.run([bash, '-c', 'echo hi'])\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_resolved_bash.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_shell_interpreter_violations(fixture)
        self.assertEqual([], violations)

    def test_scan_detects_bare_host_utility_fixture(self) -> None:
        # Regression test for issue #711: PR #701 added a test whose
        # fake wrapper script spawned subprocess.Popen(['sleep', '30'])
        # directly, which is absent from the gate rehearsal's minimal
        # PATH. The scan must flag it and name sys.executable /
        # host_tool as the fix.
        fixture_source = _POSITIVE_HOST_UTILITY_FIXTURE_SOURCE
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_bare_utility.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_host_utility_violations(fixture)
        self.assertEqual(1, len(violations))
        self.assertIn("utility 'sleep'", violations[0])
        self.assertIn("sys.executable", violations[0])
        self.assertIn("scripts.host_tool.require_host_binary", violations[0])

    def test_scan_detects_bare_host_utility_in_fake_wrapper_body(self) -> None:
        # Regression test for #701 / #711: fake wrapper scripts written
        # as string bodies containing subprocess invocations must be
        # caught by the second pass over string bodies.
        fixture_source = "_fake_wrapper(root, \"import subprocess\\nsubprocess.Popen(['sleep', '30'])\\n\")\n"
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_fake_wrapper.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_host_utility_violations(fixture)
        self.assertEqual(1, len(violations))
        self.assertIn("utility 'sleep'", violations[0])
        self.assertIn("sys.executable", violations[0])
        self.assertIn("scripts.host_tool.require_host_binary", violations[0])

    def test_scan_detects_bare_host_utility_in_fstring_wrapper_body(self) -> None:
        # Regression test for #701 / #711: f-string wrapper bodies containing
        # subprocess calls with formatted value placeholders must be
        # reconstructed and caught by the nested pass.
        fixture_source = (
            "self._fake_wrapper(\n"
            "    root,\n"
            '    "import subprocess\\n"\n'
            '    "import time\\n"\n'
            "    \"child = subprocess.Popen(['sleep', '30'])\\n\"\n"
            '    f"pathlib.Path({str(pid_path)!r}).write_text(str(child.pid))\\n"\n'
            '    "time.sleep(30)\\n",\n'
            ")\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / "fixture_with_fstring_wrapper.py"
            fixture.write_text(fixture_source, encoding="utf-8")
            violations = _bare_host_utility_violations(fixture)
        self.assertEqual(1, len(violations))
        self.assertIn("utility 'sleep'", violations[0])
        self.assertIn("sys.executable", violations[0])
        self.assertIn("scripts.host_tool.require_host_binary", violations[0])

    def test_scan_allows_sys_executable_and_require_host_binary(self) -> None:
        # The two endorsed alternatives named in the violation message
        # must never be flagged by the host-utility scan.
        for fixture_name, fixture_source in (
            (
                "fixture_with_sys_executable_sleep.py",
                (
                    "import subprocess\n"
                    "import sys\n"
                    "subprocess.Popen([sys.executable, '-c', "
                    "'import time; time.sleep(1)'])\n"
                ),
            ),
            (
                "fixture_with_resolved_sleep.py",
                (
                    "import subprocess\n"
                    "sleep_bin = require_host_binary('sleep')\n"
                    "subprocess.Popen([sleep_bin, '1'])\n"
                ),
            ),
        ):
            with self.subTest(fixture=fixture_name):
                with tempfile.TemporaryDirectory() as tmp:
                    fixture = Path(tmp) / fixture_name
                    fixture.write_text(fixture_source, encoding="utf-8")
                    violations = _bare_host_utility_violations(fixture)
                self.assertEqual([], violations)

    def test_iter_string_bodies_extracts_constants_and_fstrings(self) -> None:
        # _iter_string_bodies backs _nested_body_violations's candidate
        # collection; exercise it directly for its two candidate
        # shapes: a plain string constant and an f-string with
        # placeholder substitution for its formatted value.
        code = 'PLAIN = "echo plain"\nFSTR = f"echo {target}"\n'
        tree = ast.parse(code)
        bodies = list(_iter_string_bodies(tree))
        self.assertEqual([(1, "echo plain"), (2, "echo _placeholder")], bodies)

    def test_iter_string_bodies_skips_joined_str_children(self) -> None:
        # A string segment inside an f-string is a child of its
        # ast.JoinedStr node and must not also be yielded on its own,
        # or the candidate would be scanned twice.
        code = 'FSTR = f"prefix_{suffix}"\n'
        tree = ast.parse(code)
        bodies = list(_iter_string_bodies(tree))
        self.assertEqual([(1, "prefix__placeholder")], bodies)

    def test_try_parse_python_body(self) -> None:
        # _try_parse_python_body backs both scanners' nested-body pass;
        # exercise it directly rather than only indirectly through them.
        self.assertIsNotNone(_try_parse_python_body("x = 1"))
        self.assertIsNotNone(_try_parse_python_body("    x = 1\n"))
        self.assertIsNone(_try_parse_python_body("def syntax error"))


if __name__ == "__main__":
    unittest.main()
