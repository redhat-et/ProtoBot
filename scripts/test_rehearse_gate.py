"""Unit tests for ``scripts/rehearse_gate.py``.

The gate-rehearsal job runs the gate on the Fullsend pre-commit version
with a closed skip exception list (ADR-0005, Rehearsal). The inline
shell that once held these rules could not be tested locally, so a
regression surfaced only in CI. These tests pin each rule without
importing a third-party package of their own: they run under the
rehearsal's minimal PATH, so they use only ``python3`` and ``git``,
never ``bash`` or a POSIX utility, and they never run ``pre-commit`` or
reach the network. The ``test-rehearse-gate`` hook supplies PyYAML at
run time through ``additional_dependencies`` (``pyyaml==6.0.4``), which
the preflight's import of ``scripts/check_gate_invariant.py`` needs.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

if __package__:
    from scripts import lint as lint_module
    from scripts import rehearse_gate as rehearsal
else:
    import lint as lint_module
    import rehearse_gate as rehearsal

_IDENTITY = (
    "-c",
    "user.email=rehearsal@example.com",
    "-c",
    "user.name=Rehearsal Test",
    "-c",
    "commit.gpgsign=false",
)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run one git command in *repo* and fail the test on a non-zero exit.

    The command carries the script's own untrusted-variable strip, so a
    caller's ``GIT_DIR`` or ``GIT_WORK_TREE`` cannot redirect a command
    that names a temporary repository through ``cwd`` instead.
    """
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        env=rehearsal.without_untrusted_variables(os.environ),
        capture_output=True,
        text=True,
        check=True,
    )


def _git_result(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run one git command in *repo* without failing the test."""
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        env=rehearsal.without_untrusted_variables(os.environ),
        capture_output=True,
        text=True,
        check=False,
    )


def _init_repository(repo: Path) -> None:
    """Create a one-commit repository on the ``main`` branch."""
    _git(repo, "init", "--quiet", "--initial-branch", "main")
    no_hooks = repo / ".git" / "no-hooks"
    no_hooks.mkdir()
    _git(repo, "config", "core.hooksPath", str(no_hooks))
    (repo / "seed.txt").write_text("seed\n", encoding="utf-8")
    _git(repo, "add", "seed.txt")
    _git(repo, *_IDENTITY, "commit", "--quiet", "--message", "seed commit")


def _worktree_bytes(repo: Path) -> dict[str, bytes]:
    """Return the working-tree file bytes of *repo*, excluding its git data."""
    return {
        path.relative_to(repo).as_posix(): path.read_bytes()
        for path in sorted(repo.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(repo).parts
    }


def _snapshot(repo: Path) -> tuple[str, str, dict[str, bytes]]:
    """Return the refs, index, and worktree bytes of *repo*."""
    refs = _git(repo, "for-each-ref", "--format=%(refname) %(objectname)").stdout
    index = _git(repo, "ls-files", "--stage").stdout
    return refs, index, _worktree_bytes(repo)


class TemporaryDirectoryTestCase(unittest.TestCase):
    """A test case whose temporary directories disappear on cleanup."""

    def temporary_directory(self) -> Path:
        """Return a new temporary directory, removed at test end."""
        directory = Path(tempfile.mkdtemp(prefix="rehearse-gate-test."))
        self.addCleanup(lambda: _remove_tree(directory))
        return directory

    def setup_hooks(self) -> Path:
        """Return the empty hooks directory that setup commands name."""
        return rehearsal.empty_hooks_directory(self.temporary_directory())


def _remove_tree(path: Path) -> None:
    """Remove *path* and its contents; a missing path is already clean."""
    shutil.rmtree(path, ignore_errors=True)


@contextlib.contextmanager
def _simulate_missing_modules(*names: str) -> Iterator[None]:
    """Mask *names* out of ``sys.modules`` for the body of the block.

    Setting an entry to ``None`` makes the next ``import`` of that name
    raise ``ImportError`` instead of resolving it from ``sys.modules``,
    which is how the preflight tests simulate an ambient environment
    without PyYAML. An entry that had no prior value is popped, rather
    than restored to ``None``, so a module that was never imported
    before the test can resolve fresh afterward. Restoration happens in
    a ``finally`` block so a failed assertion inside the ``with`` still
    leaves ``sys.modules`` as it found it.
    """
    saved = {name: sys.modules.get(name) for name in names}
    try:
        for name in names:
            sys.modules[name] = None  # type: ignore[assignment]
        yield
    finally:
        for name, original in saved.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


@contextlib.contextmanager
def _evicted_from_cache(*names: str) -> Iterator[None]:
    """Pop *names* out of ``sys.modules`` so the next import runs fresh.

    Unlike ``_simulate_missing_modules``, an evicted name is not replaced with
    ``None``, so it resolves normally on its next import instead of raising.
    This is what lets a checker module's own deferred import
    (``check_gate_invariant``'s ``_load_config``'s ``import yaml``) actually
    execute and discover a name masked elsewhere by
    ``_simulate_missing_modules``, rather than failing on the checker module's
    own name before its body ever runs: masking the checker module itself,
    rather than evicting it, is indistinguishable from an unrelated broken
    import (see ``test_preflight_non_yaml_import_error_is_reraised``).
    """
    saved = {name: sys.modules.pop(name, None) for name in names}
    try:
        yield
    finally:
        for name, original in saved.items():
            if original is not None:
                sys.modules[name] = original


class SanitizerTests(unittest.TestCase):
    def test_escapes_percent_before_the_runner_can_decode_it(self) -> None:
        self.assertEqual(
            "evil%250A::error::x",
            rehearsal.sanitize_log_value("evil%0A::error::x"),
        )

    def test_removes_control_characters(self) -> None:
        self.assertEqual(
            "firstsecondthird::error::y",
            rehearsal.sanitize_log_value("first\nsecond\rthird\t::error::y"),
        )
        self.assertEqual(
            "plain",
            rehearsal.sanitize_log_value("pla\x00in\x1b\x7f"),
        )

    def test_caps_the_value_at_two_hundred_characters(self) -> None:
        self.assertEqual(200, len(rehearsal.sanitize_log_value("a" * 250)))
        self.assertEqual(
            rehearsal.MAX_LOG_VALUE_CHARS,
            len(rehearsal.sanitize_log_value("a" * 250)),
        )

    def test_removes_the_line_separator_u2028(self) -> None:
        self.assertEqual(
            "firstsecond", rehearsal.sanitize_log_value("first\u2028second")
        )

    def test_removes_the_paragraph_separator_u2029(self) -> None:
        self.assertEqual(
            "firstsecond", rehearsal.sanitize_log_value("first\u2029second")
        )

    def test_removes_the_bidi_override_u202e(self) -> None:
        self.assertEqual("safeevil", rehearsal.sanitize_log_value("safe\u202eevil"))

    def test_removes_the_zero_width_characters_u200b_and_u200d(self) -> None:
        self.assertEqual(
            "zerowidthtext",
            rehearsal.sanitize_log_value("zero\u200bwidth\u200dtext"),
        )

    def test_removes_lone_surrogates_and_private_use_characters(self) -> None:
        # A lone surrogate has no UTF-8 encoding, so it reaches the
        # sanitizer only through an escape. A private-use character has
        # a defined code point but no agreed glyph.
        self.assertEqual(
            "abc",
            rehearsal.sanitize_log_value("a\ud800b\ue000c"),
        )


class SkipLineParsingTests(unittest.TestCase):
    def test_parses_a_hook_and_reason(self) -> None:
        self.assertEqual(
            ("check-toml", "no files to check"),
            rehearsal.parse_skipped_line(
                "check-toml................................(no files to check)Skipped"
            ),
        )

    def test_extra_dots_still_parse(self) -> None:
        self.assertEqual(
            ("check-xml", "no files to check"),
            rehearsal.parse_skipped_line("check-xml..(no files to check)Skipped"),
        )

    def test_unparseable_forms_return_none(self) -> None:
        for line in (
            "check-toml....Skipped",
            "check-toml (no files to check) Skipped",
            "Skipped",
            "",
        ):
            with self.subTest(line=line):
                self.assertIsNone(rehearsal.parse_skipped_line(line))

    def test_a_hook_id_with_a_dot_is_unparseable(self) -> None:
        self.assertIsNone(
            rehearsal.parse_skipped_line("my.hook....(no files to check)Skipped")
        )


class SkipPredicateTests(TemporaryDirectoryTestCase):
    def _fail_on_skip(self, lines: list[str]) -> str | None:
        """Run the skip predicate on a log and return its error, if any."""
        log = self.temporary_directory() / "gate-run.log"
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output):
                rehearsal.fail_on_skip(log)
        except rehearsal.RehearsalError as error:
            return str(error)
        return None

    def test_allows_check_toml_and_check_xml_with_no_files(self) -> None:
        self.assertIsNone(
            self._fail_on_skip(
                [
                    "check-toml....(no files to check)Skipped",
                    "check-xml....(no files to check)Skipped",
                ]
            )
        )

    def test_allows_a_log_without_skips(self) -> None:
        self.assertIsNone(self._fail_on_skip(["ruff-check....Passed"]))
        self.assertIsNone(self._fail_on_skip([]))

    def test_rejects_a_disallowed_hook(self) -> None:
        error = self._fail_on_skip(["ruff-check....(no files to check)Skipped"])
        self.assertIsNotNone(error)
        self.assertIn("ruff-check", error)

    def test_rejects_a_disallowed_reason(self) -> None:
        error = self._fail_on_skip(["check-toml....(excluded)Skipped"])
        self.assertIsNotNone(error)
        self.assertIn("excluded", error)

    def test_rejects_an_unparseable_skip_line(self) -> None:
        error = self._fail_on_skip(["check-toml....Skipped"])
        self.assertIsNotNone(error)
        self.assertIn("cannot parse", error)

    def test_rejects_a_skipped_unittest_summary(self) -> None:
        error = self._fail_on_skip([".", "OK (skipped=2)"])
        self.assertIsNotNone(error)
        self.assertIn("A test was skipped", error)

    def test_rejects_a_skipped_pytest_summary(self) -> None:
        error = self._fail_on_skip(["2 skipped in 0.04s"])
        self.assertIsNotNone(error)
        self.assertIn("A test was skipped", error)

    def test_rejects_a_comma_separated_pytest_summary(self) -> None:
        # pytest prints `1 skipped, 5 passed` when a skip and a pass
        # share the summary line; the count precedes a comma, not a
        # space.
        error = self._fail_on_skip(["1 skipped, 5 passed in 0.04s"])
        self.assertIsNotNone(error)
        self.assertIn("A test was skipped", error)

    def test_a_zero_pytest_skip_count_is_not_a_skipped_test(self) -> None:
        self.assertIsNone(self._fail_on_skip(["5 passed, 0 skipped in 0.04s"]))

    def test_sanitizes_a_quoted_log_line(self) -> None:
        log = self.temporary_directory() / "gate-run.log"
        log.write_text("check-toml....(reason%0A)Skipped\n", encoding="utf-8")
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            self.assertRaises(rehearsal.RehearsalError),
        ):
            rehearsal.fail_on_skip(log)
        self.assertIn("%250A", output.getvalue())
        self.assertNotIn("%0A", output.getvalue())

    def test_a_line_separator_does_not_create_a_skip_line(self) -> None:
        # str.splitlines() splits on U+2028, but bash grep and read split
        # on the newline byte only. The predicate must see one line, so
        # the reason holds the separator and is not the allowed reason.
        error = self._fail_on_skip(["check-toml....(no files\u2028to check)Skipped"])
        self.assertIsNotNone(error)
        self.assertIn("another reason", error)

    def test_a_paragraph_separator_does_not_create_a_skip_line(self) -> None:
        error = self._fail_on_skip(["check-toml....(no files\u2029to check)Skipped"])
        self.assertIsNotNone(error)
        self.assertIn("another reason", error)


class EnvironmentTests(TemporaryDirectoryTestCase):
    def test_the_gate_environment_holds_exactly_six_variables(self) -> None:
        self.assertEqual(
            (
                "PATH",
                "PRE_COMMIT_HOME",
                "HOME",
                "LANG",
                "GIT_ALLOW_PROTOCOL",
                "GIT_TERMINAL_PROMPT",
            ),
            rehearsal.GATE_ENVIRONMENT_VARIABLES,
        )

    def test_isolated_environment_holds_no_inherited_variable(self) -> None:
        root = self.temporary_directory()
        environment = rehearsal.gate_environment(
            {"INHERITED": "value", "PATH": "/ambient"},
            root / "bin",
            root / "pre-commit-home",
            root / "home",
            isolated=True,
        )
        self.assertEqual(set(rehearsal.GATE_ENVIRONMENT_VARIABLES), set(environment))
        self.assertNotIn("INHERITED", environment)

    def test_job_environment_inherits_and_overrides(self) -> None:
        root = self.temporary_directory()
        environment = rehearsal.gate_environment(
            {"INHERITED": "value", "PATH": "/ambient", "LANG": "C"},
            root / "bin",
            root / "pre-commit-home",
            root / "home",
            isolated=False,
        )
        self.assertEqual("value", environment["INHERITED"])
        self.assertEqual(str(root / "bin"), environment["PATH"])
        self.assertEqual(str(root / "pre-commit-home"), environment["PRE_COMMIT_HOME"])
        self.assertEqual(str(root / "home"), environment["HOME"])
        self.assertEqual("C.UTF-8", environment["LANG"])
        self.assertEqual("file", environment["GIT_ALLOW_PROTOCOL"])
        self.assertEqual("0", environment["GIT_TERMINAL_PROMPT"])

    def test_the_job_environment_drops_the_repository_redirects(self) -> None:
        # The job run inherits the caller's environment, so an exported
        # GIT_DIR must not survive into the run.
        root = self.temporary_directory()
        base: dict[str, str] = {
            name: "/redirect" for name in rehearsal.REPOSITORY_REDIRECT_VARIABLES
        }
        base["INHERITED"] = "value"
        environment = rehearsal.gate_environment(
            base, root / "bin", root / "pre-commit-home", root / "home", isolated=False
        )
        for name in rehearsal.REPOSITORY_REDIRECT_VARIABLES:
            with self.subTest(name=name):
                self.assertNotIn(name, environment)
        self.assertEqual("value", environment["INHERITED"])

    def test_the_job_environment_drops_the_configuration_injection(self) -> None:
        # GIT_CONFIG_GLOBAL, GIT_CONFIG_COUNT, and the KEY/VALUE family
        # can supply core.hooksPath and run a hook during setup, so the
        # job run must not carry them either.
        root = self.temporary_directory()
        base: dict[str, str] = {
            name: "/injected" for name in rehearsal.GIT_CONFIGURATION_VARIABLES
        }
        base["GIT_CONFIG_KEY_0"] = "core.hooksPath"
        base["GIT_CONFIG_VALUE_0"] = "/hooks"
        base["INHERITED"] = "value"
        environment = rehearsal.gate_environment(
            base, root / "bin", root / "pre-commit-home", root / "home", isolated=False
        )
        for name in base:
            if name == "INHERITED":
                continue
            with self.subTest(name=name):
                self.assertNotIn(name, environment)
        self.assertEqual("value", environment["INHERITED"])

    def test_the_job_environment_drops_the_host_configuration(self) -> None:
        # Git reads $XDG_CONFIG_HOME/git/config and
        # $XDG_CONFIG_HOME/git/ignore independently of HOME, so an
        # exported XDG_CONFIG_HOME (or GIT_CONFIG) must not reach the job
        # run. The isolated run keeps exactly its six variables.
        root = self.temporary_directory()
        base = {
            "INHERITED": "value",
            "XDG_CONFIG_HOME": "/caller-xdg",
            "GIT_CONFIG": "/caller-config",
        }
        job = rehearsal.gate_environment(
            base, root / "bin", root / "pre-commit-home", root / "home", isolated=False
        )
        self.assertNotIn("XDG_CONFIG_HOME", job)
        self.assertNotIn("GIT_CONFIG", job)
        self.assertEqual("value", job["INHERITED"])
        isolated = rehearsal.gate_environment(
            base, root / "bin", root / "pre-commit-home", root / "home", isolated=True
        )
        self.assertEqual(set(rehearsal.GATE_ENVIRONMENT_VARIABLES), set(isolated))
        self.assertEqual(6, len(isolated))
        self.assertNotIn("XDG_CONFIG_HOME", isolated)
        self.assertNotIn("GIT_CONFIG", isolated)


class UntrustedVariableSetTests(unittest.TestCase):
    """The stripped sets are closed: deleting a name must fail a test."""

    def test_the_repository_redirect_set_is_closed(self) -> None:
        self.assertEqual(
            (
                "GIT_DIR",
                "GIT_WORK_TREE",
                "GIT_INDEX_FILE",
                "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY",
                "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                "GIT_CEILING_DIRECTORIES",
                "GIT_NAMESPACE",
                "GIT_PREFIX",
                "GIT_GRAFT_FILE",
            ),
            rehearsal.REPOSITORY_REDIRECT_VARIABLES,
        )

    def test_the_configuration_injection_set_is_closed(self) -> None:
        self.assertEqual(
            (
                "GIT_CONFIG",
                "GIT_CONFIG_GLOBAL",
                "GIT_CONFIG_SYSTEM",
                "GIT_CONFIG_NOSYSTEM",
                "GIT_CONFIG_PARAMETERS",
                "GIT_CONFIG_COUNT",
            ),
            rehearsal.GIT_CONFIGURATION_VARIABLES,
        )

    def test_the_configuration_injection_prefixes_are_closed(self) -> None:
        self.assertEqual(
            ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"),
            rehearsal.GIT_CONFIGURATION_VARIABLE_PREFIXES,
        )

    def test_the_host_configuration_set_is_closed(self) -> None:
        self.assertEqual(
            ("XDG_CONFIG_HOME",),
            rehearsal.HOST_CONFIGURATION_VARIABLES,
        )

    def test_the_untrusted_set_is_the_closed_union(self) -> None:
        self.assertEqual(
            (
                rehearsal.REPOSITORY_REDIRECT_VARIABLES
                + rehearsal.GIT_CONFIGURATION_VARIABLES
                + ("XDG_CONFIG_HOME",)
            ),
            rehearsal.UNTRUSTED_ENVIRONMENT_VARIABLES,
        )
        self.assertEqual(
            len(rehearsal.UNTRUSTED_ENVIRONMENT_VARIABLES),
            len(set(rehearsal.UNTRUSTED_ENVIRONMENT_VARIABLES)),
        )

    def test_the_prefix_family_is_untrusted(self) -> None:
        for name in ("GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_12", "XDG_CONFIG_HOME"):
            with self.subTest(name=name):
                self.assertTrue(rehearsal.is_untrusted_variable(name))
        for name in ("PATH", "HOME"):
            with self.subTest(name=name):
                self.assertFalse(rehearsal.is_untrusted_variable(name))
        self.assertTrue(rehearsal.is_untrusted_variable("GIT_CONFIG"))


class SetupConfigurationTests(TemporaryDirectoryTestCase):
    """Setup reads no caller configuration and carries an empty HOME."""

    def test_the_setup_configuration_environment_is_closed(self) -> None:
        self.assertEqual(
            {
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_SYSTEM": "/dev/null",
                "GIT_CONFIG_NOSYSTEM": "1",
            },
            rehearsal.SETUP_CONFIGURATION_ENVIRONMENT,
        )
        self.assertLessEqual(
            set(rehearsal.SETUP_CONFIGURATION_ENVIRONMENT),
            set(rehearsal.GIT_CONFIGURATION_VARIABLES),
        )

    def test_empty_hooks_directory_creates_an_empty_setup_home(self) -> None:
        root = self.temporary_directory()
        hooks_directory = rehearsal.empty_hooks_directory(root)
        home = rehearsal.setup_home_directory(hooks_directory)
        self.assertEqual(root / rehearsal.SETUP_HOME_DIRECTORY_NAME, home)
        self.assertEqual([], list(home.iterdir()))


class MinimalPathTests(TemporaryDirectoryTestCase):
    def test_the_minimal_path_holds_exactly_three_tools(self) -> None:
        self.assertEqual(("git", "python3", "pre-commit"), rehearsal.MINIMAL_PATH_TOOLS)
        self.assertEqual(3, len(rehearsal.MINIMAL_PATH_TOOLS))

    def test_the_forbidden_tool_set_is_closed(self) -> None:
        self.assertEqual(
            ("go", "gofmt", "node", "npm", "uvx"),
            rehearsal.FORBIDDEN_PATH_TOOLS,
        )

    def test_the_gate_run_arguments_keep_verbose_and_no_color(self) -> None:
        # --verbose makes pre-commit print a passing hook's output, so
        # the skip predicate can see an `OK (skipped=N)` summary;
        # --color=never keeps the saved log free of ANSI escapes.
        self.assertEqual(
            ("run", "--all-files", "--verbose", "--color=never"),
            rehearsal.GATE_RUN_ARGUMENTS,
        )

    def test_the_deny_probe_names_the_pre_commit_hooks_repository(self) -> None:
        self.assertEqual(
            "https://github.com/pre-commit/pre-commit-hooks",
            rehearsal.PRE_COMMIT_HOOKS_REPOSITORY,
        )

    def test_create_minimal_path_links_only_the_three_tools(self) -> None:
        root = self.temporary_directory()
        pre_commit = root / "fake-pre-commit"
        pre_commit.write_text("#!/bin/sh\n", encoding="utf-8")
        python3 = Path(os.path.realpath(sys.executable))
        minimal_bin = rehearsal.create_minimal_path(root / "bin", python3, pre_commit)
        self.assertEqual(
            sorted(rehearsal.MINIMAL_PATH_TOOLS),
            sorted(entry.name for entry in minimal_bin.iterdir()),
        )
        for name in rehearsal.MINIMAL_PATH_TOOLS:
            with self.subTest(name=name):
                self.assertTrue((minimal_bin / name).is_symlink())
        self.assertEqual(python3, Path(os.readlink(minimal_bin / "python3")))
        self.assertEqual(pre_commit, Path(os.readlink(minimal_bin / "pre-commit")))


class MinimalBinDirectoryTests(TemporaryDirectoryTestCase):
    """The minimal PATH must stay inside a virtual environment."""

    def test_a_virtual_environment_keeps_the_directory_inside_it(self) -> None:
        root = self.temporary_directory()
        venv = root / "venv"
        (venv / "bin").mkdir(parents=True)
        python3 = venv / "bin" / "python3"
        python3.write_text("", encoding="utf-8")
        (venv / rehearsal.VIRTUAL_ENVIRONMENT_MARKER_FILE).write_text(
            "home = /usr\n", encoding="utf-8"
        )
        minimal_bin = rehearsal.minimal_bin_directory(root, python3)
        self.assertEqual(venv, minimal_bin.parent)
        self.assertTrue(
            minimal_bin.name.startswith(rehearsal.GATE_BIN_DIRECTORY_PREFIX),
            minimal_bin.name,
        )
        self.assertTrue(minimal_bin.is_dir())

    def test_each_rehearsal_gets_a_unique_directory(self) -> None:
        # A fixed name could reuse a directory the caller already held,
        # and cleanup would then remove a directory the rehearsal did
        # not create.
        root = self.temporary_directory()
        venv = root / "venv"
        (venv / "bin").mkdir(parents=True)
        python3 = venv / "bin" / "python3"
        python3.write_text("", encoding="utf-8")
        (venv / rehearsal.VIRTUAL_ENVIRONMENT_MARKER_FILE).write_text(
            "home = /usr\n", encoding="utf-8"
        )
        first = rehearsal.minimal_bin_directory(root, python3)
        second = rehearsal.minimal_bin_directory(root, python3)
        self.assertNotEqual(first, second)
        self.assertTrue(first.is_dir())
        self.assertTrue(second.is_dir())

    def test_a_plain_interpreter_keeps_the_directory_in_the_work_root(self) -> None:
        root = self.temporary_directory()
        python3 = root / "interpreter" / "bin" / "python3"
        python3.parent.mkdir(parents=True)
        python3.write_text("", encoding="utf-8")
        self.assertEqual(
            root / rehearsal.MINIMAL_BIN_DIRECTORY_NAME,
            rehearsal.minimal_bin_directory(root, python3),
        )

    def test_the_layout_keeps_the_venv_prefix_and_site_packages(self) -> None:
        # A python3 symlink outside the venv makes CPython run the base
        # interpreter without pyvenv.cfg, so the venv site-packages that
        # the `python3 scripts/...` hooks need disappear. A symlink
        # inside the venv keeps sys.prefix at the venv root.
        root = self.temporary_directory()
        venv = root / "venv"
        created = subprocess.run(
            [sys.executable, "-m", "venv", "--without-pip", str(venv)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, created.returncode, created.stderr)
        python3 = venv / "bin" / "python3"
        minimal_bin = rehearsal.minimal_bin_directory(root, python3)
        os.symlink(str(python3), str(minimal_bin / "python3"))
        result = subprocess.run(
            [
                str(minimal_bin / "python3"),
                "-c",
                "import sys; print(sys.prefix)",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(venv.resolve(), Path(result.stdout.strip()).resolve())


class ExternalGateBinCleanupTests(TemporaryDirectoryTestCase):
    """A caller's virtual environment does not keep a rehearsal artifact."""

    def test_an_external_gate_bin_directory_is_removed(self) -> None:
        root = self.temporary_directory()
        external = root / "venv" / f"{rehearsal.GATE_BIN_DIRECTORY_PREFIX}abc"
        external.mkdir(parents=True)
        work_root = root / "work"
        work_root.mkdir()
        rehearsal.remove_external_gate_bin(external, work_root)
        self.assertFalse(external.exists())

    def test_a_gate_bin_directory_in_the_work_root_is_kept(self) -> None:
        # The work root, or the rehearsal venv inside it, goes as a
        # whole, so cleanup leaves this directory to that removal.
        root = self.temporary_directory()
        work_root = root / "work"
        minimal_bin = work_root / "venv" / f"{rehearsal.GATE_BIN_DIRECTORY_PREFIX}abc"
        minimal_bin.mkdir(parents=True)
        rehearsal.remove_external_gate_bin(minimal_bin, work_root)
        self.assertTrue(minimal_bin.exists())

    def test_a_pre_existing_directory_is_not_selected_or_removed(self) -> None:
        # A caller may already hold a `gate-bin` directory. The script
        # creates a unique directory instead, so cleanup cannot delete
        # the caller's directory.
        root = self.temporary_directory()
        venv = root / "venv"
        (venv / "bin").mkdir(parents=True)
        python3 = venv / "bin" / "python3"
        python3.write_text("", encoding="utf-8")
        (venv / rehearsal.VIRTUAL_ENVIRONMENT_MARKER_FILE).write_text(
            "home = /usr\n", encoding="utf-8"
        )
        existing = venv / "gate-bin"
        existing.mkdir()
        sentinel = existing / "keep.txt"
        sentinel.write_text("keep\n", encoding="utf-8")
        minimal_bin = rehearsal.minimal_bin_directory(root, python3)
        self.assertNotEqual(existing, minimal_bin)
        rehearsal.remove_external_gate_bin(minimal_bin, work_root=root / "work")
        self.assertFalse(minimal_bin.exists())
        self.assertTrue(sentinel.exists())


class EmptyDirectoryTests(TemporaryDirectoryTestCase):
    def test_an_empty_directory_passes(self) -> None:
        directory = rehearsal.fresh_directory(self.temporary_directory() / "home")
        rehearsal.require_empty_directory(directory)

    def test_a_non_empty_directory_fails(self) -> None:
        directory = rehearsal.fresh_directory(self.temporary_directory() / "home")
        (directory / "entry").write_text("x", encoding="utf-8")
        with self.assertRaises(rehearsal.RehearsalError) as caught:
            rehearsal.require_empty_directory(directory)
        self.assertIn("not empty", str(caught.exception))

    def test_a_missing_directory_fails(self) -> None:
        with self.assertRaises(rehearsal.RehearsalError):
            rehearsal.require_empty_directory(self.temporary_directory() / "absent")

    def test_cleanup_removes_read_only_hook_files(self) -> None:
        # virtualenv seeds read-only files into the per-run HOME, and a
        # passing rehearsal must still exit 0, so cleanup must not fail
        # on an unwritable directory.
        root = self.temporary_directory() / "rehearsal"
        read_only = root / "home" / ".cache" / "wheel"
        read_only.mkdir(parents=True)
        (read_only / "pip").write_text("x", encoding="utf-8")
        read_only.chmod(0o555)
        rehearsal.remove_rehearsal_tree(root)
        self.assertFalse(root.exists())


class GateEnvironmentProbeTests(TemporaryDirectoryTestCase):
    def _minimal_bin(self) -> Path:
        root = self.temporary_directory()
        pre_commit = root / "fake-pre-commit"
        pre_commit.write_text("#!/bin/sh\n", encoding="utf-8")
        return rehearsal.create_minimal_path(
            root / "bin", Path(os.path.realpath(sys.executable)), pre_commit
        )

    def _environment(self, minimal_bin: Path) -> dict[str, str]:
        root = minimal_bin.parent
        return rehearsal.gate_environment(
            os.environ,
            minimal_bin,
            root / "pre-commit-home",
            root / "home",
            isolated=True,
        )

    @staticmethod
    def _denied(_repo_root: Path, _environment: object, **_kwargs: object) -> bool:
        return False

    def test_a_visible_refs_heads_main_fails(self) -> None:
        repo = self.temporary_directory() / "repository"
        repo.mkdir()
        _init_repository(repo)
        minimal_bin = self._minimal_bin()
        with self.assertRaises(rehearsal.RehearsalError) as caught:
            rehearsal.verify_gate_environment(
                repo,
                minimal_bin,
                self._environment(minimal_bin),
                hooks_directory=self.setup_hooks(),
                ls_remote_succeeds=self._denied,
            )
        self.assertIn("refs/heads/main", str(caught.exception))

    def test_a_visible_refs_remotes_origin_main_fails(self) -> None:
        repo = self.temporary_directory() / "repository"
        repo.mkdir()
        _init_repository(repo)
        _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        _git(repo, "update-ref", "-d", "refs/heads/main")
        minimal_bin = self._minimal_bin()
        with self.assertRaises(rehearsal.RehearsalError) as caught:
            rehearsal.verify_gate_environment(
                repo,
                minimal_bin,
                self._environment(minimal_bin),
                hooks_directory=self.setup_hooks(),
                ls_remote_succeeds=self._denied,
            )
        self.assertIn("refs/remotes/origin/main", str(caught.exception))

    def test_an_ambient_forbidden_tool_fails(self) -> None:
        repo = self.temporary_directory() / "repository"
        repo.mkdir()
        _init_repository(repo)
        _git(repo, "checkout", "--quiet", "--detach")
        _git(repo, "update-ref", "-d", "refs/heads/main")
        minimal_bin = self._minimal_bin()
        ambient = minimal_bin / "go"
        ambient.write_text("#!/bin/sh\n", encoding="utf-8")
        ambient.chmod(0o755)
        with self.assertRaises(rehearsal.RehearsalError) as caught:
            rehearsal.verify_gate_environment(
                repo,
                minimal_bin,
                self._environment(minimal_bin),
                hooks_directory=self.setup_hooks(),
                ls_remote_succeeds=self._denied,
            )
        self.assertIn("go resolves on the minimal PATH", str(caught.exception))

    def test_an_active_vcs_transport_fails(self) -> None:
        repo = self.temporary_directory() / "repository"
        repo.mkdir()
        _init_repository(repo)
        _git(repo, "checkout", "--quiet", "--detach")
        _git(repo, "update-ref", "-d", "refs/heads/main")
        minimal_bin = self._minimal_bin()
        with self.assertRaises(rehearsal.RehearsalError) as caught:
            rehearsal.verify_gate_environment(
                repo,
                minimal_bin,
                self._environment(minimal_bin),
                hooks_directory=self.setup_hooks(),
                ls_remote_succeeds=lambda *_args, **_kwargs: True,
            )
        self.assertIn("VCS access is not denied", str(caught.exception))

    def test_a_clean_environment_passes(self) -> None:
        repo = self.temporary_directory() / "repository"
        repo.mkdir()
        _init_repository(repo)
        _git(repo, "checkout", "--quiet", "--detach")
        _git(repo, "update-ref", "-d", "refs/heads/main")
        minimal_bin = self._minimal_bin()
        rehearsal.verify_gate_environment(
            repo,
            minimal_bin,
            self._environment(minimal_bin),
            hooks_directory=self.setup_hooks(),
            ls_remote_succeeds=self._denied,
        )


class MirrorOriginRemoteTests(TemporaryDirectoryTestCase):
    def _repository(self, name: str) -> Path:
        repo = self.temporary_directory() / name
        repo.mkdir()
        _git(repo, "init", "--quiet", "--initial-branch", "main")
        return repo

    def test_the_copy_keeps_the_source_remote_url(self) -> None:
        # A copy made from a worktree would otherwise keep a local
        # origin, which the file protocol allows; the copy must keep the
        # source URL so a fetch meets the same denial CI applies.
        source = self._repository("source")
        _git(
            source,
            "remote",
            "add",
            "origin",
            "https://github.com/redhat-et/ProtoBot",
        )
        destination = self._repository("destination")
        rehearsal.mirror_origin_remote(
            source, destination, hooks_directory=self.setup_hooks()
        )
        self.assertEqual(
            "https://github.com/redhat-et/ProtoBot",
            _git(destination, "remote", "get-url", "origin").stdout.strip(),
        )

    def test_a_source_without_origin_leaves_the_copy_without_one(self) -> None:
        source = self._repository("source")
        destination = self._repository("destination")
        _git(destination, "remote", "add", "origin", "https://example.invalid/x")
        rehearsal.mirror_origin_remote(
            source, destination, hooks_directory=self.setup_hooks()
        )
        removed = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=str(destination),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(0, removed.returncode)


class PrepareCopyTests(TemporaryDirectoryTestCase):
    def _repository(self) -> tuple[Path, str]:
        repo = self.temporary_directory() / "repository"
        repo.mkdir()
        _init_repository(repo)
        _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        return repo, _git(repo, "rev-parse", "HEAD").stdout.strip()

    def test_default_rehearsal_stages_untracked_files(self) -> None:
        # pre-commit run --all-files lists tracked files only, so a new
        # hook script must be staged in the copy; otherwise its hook
        # reports "no files to check" and the rehearsal fails.
        repo, _head = self._repository()
        (repo / "new_hook.py").write_text("value = 1\n", encoding="utf-8")
        rehearsal.prepare_copy(repo, None, hooks_directory=self.setup_hooks())
        tracked = _git(repo, "ls-files").stdout.splitlines()
        self.assertIn("new_hook.py", tracked)
        self.assertEqual(
            128,
            _git_result(
                repo, "rev-parse", "--verify", "refs/remotes/origin/main"
            ).returncode,
        )

    def test_default_rehearsal_keeps_force_added_ignored_files(self) -> None:
        # The copy's index is reset to HEAD, so a path the source tracks
        # in its index but not in HEAD is missing unless the source
        # index is carried across. A force-added ignored file must stay
        # visible; a plain untracked ignored file must keep normal ignore
        # behaviour.
        root = self.temporary_directory()
        source = root / "source"
        source.mkdir()
        _init_repository(source)
        (source / ".gitignore").write_text("*.log\n", encoding="utf-8")
        _git(source, "add", ".gitignore")
        _git(source, *_IDENTITY, "commit", "--quiet", "--message", "ignore")
        (source / "tracked.log").write_text("tracked\n", encoding="utf-8")
        _git(source, "add", "--force", "tracked.log")
        (source / "untracked.log").write_text("untracked\n", encoding="utf-8")

        copy = root / "copy"
        hooks_directory = self.setup_hooks()
        rehearsal.copy_repository(source, copy)
        rehearsal.materialize_git_directory(
            source, copy, hooks_directory=hooks_directory
        )
        self.assertNotIn("tracked.log", _git(copy, "ls-files").stdout.splitlines())
        rehearsal.prepare_copy(
            copy,
            None,
            hooks_directory=hooks_directory,
            source_root=source,
        )
        tracked = _git(copy, "ls-files").stdout.splitlines()
        self.assertIn("tracked.log", tracked)
        self.assertNotIn("untracked.log", tracked)

    def test_revision_rehearsal_drops_untracked_files(self) -> None:
        repo, head = self._repository()
        (repo / "untracked.txt").write_text("x\n", encoding="utf-8")
        rehearsal.prepare_copy(repo, head, hooks_directory=self.setup_hooks())
        self.assertFalse((repo / "untracked.txt").exists())
        self.assertEqual(
            128,
            _git_result(repo, "rev-parse", "--verify", "refs/heads/main").returncode,
        )

    def test_revision_rehearsal_drops_ignored_files(self) -> None:
        # --rev rehearses exactly the committed tree, so a file that the
        # working tree ignored must not survive into the run.
        repo, _head = self._repository()
        (repo / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
        _git(repo, "add", ".gitignore")
        _git(repo, *_IDENTITY, "commit", "--quiet", "--message", "ignore")
        head = _git(repo, "rev-parse", "HEAD").stdout.strip()
        (repo / "ignored.txt").write_text("x\n", encoding="utf-8")
        rehearsal.prepare_copy(repo, head, hooks_directory=self.setup_hooks())
        self.assertFalse((repo / "ignored.txt").exists())


class CopyConfigurationTests(TemporaryDirectoryTestCase):
    def test_copy_repository_excludes_nested_claude_worktrees(self) -> None:
        # shutil.ignore_patterns matches a basename at any depth, so
        # ``.worktrees`` excludes any entry named ``.worktrees`` at any
        # depth but never a nested ``.claude/worktrees/`` Claude Code
        # session worktree: its basename is ``worktrees`` (no leading
        # dot). Both are host state and must be excluded from the
        # rehearsal copy (#734), while the rest of ``.claude/`` and
        # tracked files survive. A sibling ``worktrees`` directory
        # outside ``.claude`` must also survive: a predicate that
        # dropped the ``.claude`` parent check (excluding any
        # ``worktrees`` entry regardless of parent) would still pass
        # without that sibling directory.
        source = self.temporary_directory() / "source"
        source.mkdir()
        (source / ".worktrees" / "session1").mkdir(parents=True)
        (source / ".worktrees" / "session1" / "file.txt").write_text(
            "data", encoding="utf-8"
        )
        (source / ".claude" / "worktrees" / "session2").mkdir(parents=True)
        (source / ".claude" / "worktrees" / "session2" / "file.txt").write_text(
            "data", encoding="utf-8"
        )
        (source / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
        (source / "tracked.txt").write_text("ok", encoding="utf-8")
        (source / "worktrees" / "session3").mkdir(parents=True)
        (source / "worktrees" / "session3" / "file.txt").write_text(
            "keep", encoding="utf-8"
        )

        destination = self.temporary_directory() / "destination"
        rehearsal.copy_repository(source, destination)

        self.assertTrue((destination / "tracked.txt").exists())
        self.assertTrue((destination / ".claude" / "settings.json").exists())
        self.assertTrue((destination / "worktrees" / "session3" / "file.txt").exists())
        self.assertFalse((destination / ".worktrees").exists())
        self.assertFalse((destination / ".claude" / "worktrees").exists())

    def test_hooks_and_hook_settings_are_removed_before_the_checkout(self) -> None:
        # A developer's core.hooksPath, core.fsmonitor, core.worktree, or
        # .git/hooks entry could run a command or redirect the working
        # tree during setup. The copy must lose all of them before it is
        # checked out.
        repo = self.temporary_directory() / "repository"
        repo.mkdir()
        _init_repository(repo)
        marker = repo.parent / "hook-ran"
        hooks = repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        post_checkout = hooks / "post-checkout"
        post_checkout.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
        post_checkout.chmod(0o755)
        _git(repo, "config", "core.fsmonitor", f"touch '{marker}'")
        elsewhere = repo.parent / "elsewhere"
        elsewhere.mkdir()
        _git(repo, "config", "core.worktree", str(elsewhere))
        rehearsal.prepare_copy(repo, None, hooks_directory=self.setup_hooks())
        self.assertFalse(hooks.exists())
        for key in ("core.hooksPath", "core.fsmonitor", "core.worktree"):
            with self.subTest(key=key):
                self.assertNotEqual(
                    0, _git_result(repo, "config", "--get", key).returncode
                )
        self.assertFalse(marker.exists())


class RepositoryRedirectTests(TemporaryDirectoryTestCase):
    """A caller's redirect variables must not reach a setup command."""

    def _victim(self) -> Path:
        """Return a repository with a branch and a staged edit."""
        victim = self.temporary_directory() / "victim"
        victim.mkdir()
        _init_repository(victim)
        (victim / "staged.txt").write_text("staged\n", encoding="utf-8")
        _git(victim, "add", "staged.txt")
        return victim

    def _copy(self) -> tuple[Path, str]:
        """Return a throwaway copy and its head commit."""
        copy = self.temporary_directory() / "copy"
        copy.mkdir()
        _init_repository(copy)
        return copy, _git(copy, "rev-parse", "HEAD").stdout.strip()

    def _assert_victim_unchanged(self, variable: str) -> None:
        victim = self._victim()
        copy, head = self._copy()
        redirect = str(victim / ".git") if variable == "GIT_DIR" else str(victim)
        before = _snapshot(victim)
        with mock.patch.dict(os.environ, {variable: redirect}):
            rehearsal.prepare_copy(copy, head, hooks_directory=self.setup_hooks())
        self.assertEqual(before, _snapshot(victim))

    def test_git_dir_does_not_redirect_the_copy_preparation(self) -> None:
        # GIT_DIR pointed at the victim once made the update-ref that
        # deletes refs/heads/main delete the victim's branch.
        self._assert_victim_unchanged("GIT_DIR")

    def test_git_work_tree_does_not_redirect_the_copy_preparation(self) -> None:
        self._assert_victim_unchanged("GIT_WORK_TREE")


class SetupHazardTests(TemporaryDirectoryTestCase):
    """Setup must not run a hook or reach a redirected working tree."""

    def _source(self) -> tuple[Path, str]:
        """Return a source on a feature branch and its HEAD commit."""
        source = self.temporary_directory() / "source"
        source.mkdir()
        _init_repository(source)
        _git(source, "checkout", "--quiet", "-b", "feature/topic")
        (source / "feature.txt").write_text("feature\n", encoding="utf-8")
        _git(source, "add", "feature.txt")
        _git(source, *_IDENTITY, "commit", "--quiet", "--message", "feature")
        return source, _git(source, "rev-parse", "HEAD").stdout.strip()

    def _prepare(self, source: Path) -> Path:
        """Run the full preparation on a throwaway copy and return it."""
        copy = self.temporary_directory() / "copy"
        hooks_directory = self.setup_hooks()
        rehearsal.copy_repository(source, copy)
        rehearsal.materialize_git_directory(
            source, copy, hooks_directory=hooks_directory
        )
        rehearsal.mirror_origin_remote(source, copy, hooks_directory=hooks_directory)
        rehearsal.prepare_copy(
            copy, None, hooks_directory=hooks_directory, source_root=source
        )
        return copy

    def _hook_configuration(self, root: Path, marker: Path) -> tuple[Path, Path]:
        """Return a config file and hook directory that run a hook."""
        hooks = root / "global-hooks"
        hooks.mkdir()
        hook = hooks / "post-checkout"
        hook.write_text(f"#!/bin/sh\n: > '{marker}'\n", encoding="utf-8")
        hook.chmod(0o755)
        config = root / "global-config"
        config.write_text(f"[core]\n\thooksPath = {hooks}\n", encoding="utf-8")
        return config, hooks

    def _home_with_global_configuration(self, root: Path, configuration: str) -> Path:
        """Return a temporary home whose ``.gitconfig`` holds *configuration*."""
        home = root / "home"
        home.mkdir()
        (home / ".gitconfig").write_text(configuration, encoding="utf-8")
        return home

    def _unisolated_environment(self, home: Path) -> dict[str, str]:
        """Return the old setup environment: the caller's HOME, no overrides."""
        return rehearsal.without_untrusted_variables({**os.environ, "HOME": str(home)})

    def _control_add_all(self, root: Path, home: Path, marker: Path) -> None:
        """Prove a global clean filter fires without the setup isolation."""
        control = root / "control"
        control.mkdir()
        _init_repository(control)
        (control / ".gitattributes").write_text("* filter=evil\n", encoding="utf-8")
        (control / "data.txt").write_text("data\n", encoding="utf-8")
        result = subprocess.run(
            ["git", "add", "--all"],
            cwd=str(control),
            env=self._unisolated_environment(home),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(marker.exists())
        marker.unlink()

    def _control_clone(self, root: Path, home: Path, source: Path) -> Path:
        """Prove a global URL rewrite applies without the setup isolation."""
        control = root / "control-clone"
        result = subprocess.run(
            ["git", "clone", "--quiet", str(source), str(control)],
            cwd=str(root),
            env=self._unisolated_environment(home),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        return control

    def test_a_local_core_worktree_does_not_reach_a_victim(self) -> None:
        # A copied .git/config with core.worktree made the setup
        # checkout and add act on the victim's worktree. The copy now
        # always gets a fresh git directory, so the key is never copied.
        source, source_head = self._source()
        victim = self.temporary_directory() / "victim"
        victim.mkdir()
        _init_repository(victim)
        (victim / "tracked.txt").write_text("tracked\n", encoding="utf-8")
        _git(victim, "add", "tracked.txt")
        _git(victim, "config", "core.worktree", str(victim))
        before = _snapshot(victim)

        _git(
            source,
            "config",
            "--file",
            str(source / ".git" / "config"),
            "core.worktree",
            str(victim),
        )
        default_head = _git(source, "rev-parse", "refs/heads/main").stdout.strip()
        copy = self._prepare(source)

        self.assertEqual(before, _snapshot(victim))
        self.assertNotEqual(
            0, _git_result(copy, "config", "--get", "core.worktree").returncode
        )
        # A clone's HEAD is the source's default branch. A feature-branch
        # source must rehearse at its own tip instead.
        self.assertNotEqual(default_head, source_head)
        self.assertEqual(source_head, _git(copy, "rev-parse", "HEAD").stdout.strip())

    def _control_checkout(
        self, root: Path, environment: dict[str, str], marker: Path
    ) -> None:
        """Prove the fixture hook fires when git reads the configuration."""
        control = root / "control"
        control.mkdir()
        for args in (
            ["git", "init", "--quiet", "--initial-branch", "main"],
            [
                "git",
                "-c",
                "user.email=control@example.com",
                "-c",
                "user.name=Control",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "--quiet",
                "--allow-empty",
                "--message",
                "seed",
            ],
            ["git", "checkout", "--detach"],
        ):
            subprocess.run(
                args,
                cwd=str(control),
                env=environment,
                capture_output=True,
                text=True,
                check=True,
            )
        self.assertTrue(marker.exists())
        marker.unlink()

    def test_a_global_hook_path_does_not_run_a_hook(self) -> None:
        # Control: the fixture hook fires when git reads the file
        # directly, so the passing assertion below is not vacuous.
        root = self.temporary_directory()
        marker = root / "hook-ran"
        config, _hooks = self._hook_configuration(root, marker)
        self._control_checkout(
            root, {**os.environ, "GIT_CONFIG_GLOBAL": str(config)}, marker
        )

        source, _head = self._source()
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(config)}):
            self._prepare(source)
        self.assertFalse(marker.exists())

    def test_the_default_global_configuration_cannot_run_a_hook(self) -> None:
        # The untrusted-variable strip does not cover the default
        # $HOME/.gitconfig, so the command-line core.hooksPath is what
        # stops that channel.
        root = self.temporary_directory()
        marker = root / "hook-ran"
        config, _hooks = self._hook_configuration(root, marker)
        home = root / "home"
        home.mkdir()
        shutil.copyfile(config, home / ".gitconfig")
        environment = {**os.environ, "HOME": str(home)}
        self._control_checkout(root, environment, marker)

        source, _head = self._source()
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            self._prepare(source)
        self.assertFalse(marker.exists())

    def test_a_global_clean_filter_does_not_run_during_setup(self) -> None:
        # A global filter.*.clean runs during `git add --all`; the setup
        # commands read no global configuration, so the copy stages the
        # file without running the caller's command.
        root = self.temporary_directory()
        marker = root / "filter-ran"
        home = self._home_with_global_configuration(
            root, f'[filter "evil"]\n\tclean = : > "{marker}"\n'
        )
        self._control_add_all(root, home, marker)

        source, _head = self._source()
        (source / ".gitattributes").write_text("* filter=evil\n", encoding="utf-8")
        (source / "data.txt").write_text("data\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            copy = self._prepare(source)
        self.assertFalse(marker.exists())
        self.assertIn("data.txt", _git(copy, "ls-files").stdout.splitlines())

    def test_a_global_url_rewrite_does_not_change_the_clone_source(self) -> None:
        # A global url.*.insteadOf rewrites the clone source. With the
        # isolation the copy comes from the source, so its HEAD, refs,
        # and working tree all carry source history, not the second
        # repository's extra branch.
        root = self.temporary_directory()
        source, source_head = self._source()
        second = root / "second"
        second.mkdir()
        _init_repository(second)
        _git(second, "checkout", "--quiet", "-b", "other")
        (second / "other.txt").write_text("other\n", encoding="utf-8")
        _git(second, "add", "other.txt")
        _git(second, *_IDENTITY, "commit", "--quiet", "--message", "other")
        second_head = _git(second, "rev-parse", "HEAD").stdout.strip()
        home = self._home_with_global_configuration(
            root, f'[url "{second}"]\n\tinsteadOf = {source}\n'
        )

        control = self._control_clone(root, home, source)
        self.assertEqual(second_head, _git(control, "rev-parse", "HEAD").stdout.strip())

        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            copy = self._prepare(source)
        self.assertEqual(source_head, _git(copy, "rev-parse", "HEAD").stdout.strip())
        self.assertEqual(_worktree_bytes(source), _worktree_bytes(copy))

        source_objects = set(_git(source, "rev-list", "--all").stdout.split())
        for line in _git(
            copy, "for-each-ref", "--format=%(refname) %(objectname)"
        ).stdout.splitlines():
            ref, sha = line.split()
            with self.subTest(ref=ref):
                self.assertIn(sha, source_objects)
        self.assertEqual(
            _git(source, "rev-parse", "refs/heads/feature/topic").stdout.strip(),
            _git(copy, "rev-parse", "refs/heads/feature/topic").stdout.strip(),
        )
        self.assertNotIn(second_head, _git(copy, "rev-list", "--all").stdout.split())
        for second_ref in ("refs/heads/other", "refs/remotes/origin/other"):
            with self.subTest(ref=second_ref):
                self.assertNotEqual(
                    0,
                    _git_result(copy, "rev-parse", "--verify", second_ref).returncode,
                )

    def test_injected_configuration_does_not_run_a_hook(self) -> None:
        root = self.temporary_directory()
        marker = root / "hook-ran"
        _config, hooks = self._hook_configuration(root, marker)
        source, _head = self._source()
        injected = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": str(hooks),
        }
        with mock.patch.dict(os.environ, injected):
            self._prepare(source)
        self.assertFalse(marker.exists())

    def test_git_config_does_not_reach_a_setup_command(self) -> None:
        # GIT_CONFIG names one configuration file. If it reached a setup
        # command, the copy's config writes (mirror_origin_remote and
        # neutralize_copy_configuration) would target the caller's file.
        root = self.temporary_directory()
        caller_config = root / "caller-config"
        caller_config.write_text("[core]\n\tbare = false\n", encoding="utf-8")
        original = caller_config.read_bytes()
        source, _head = self._source()
        _git(source, "remote", "add", "origin", "https://example.invalid/source")
        with mock.patch.dict(os.environ, {"GIT_CONFIG": str(caller_config)}):
            self._prepare(source)
        self.assertEqual(original, caller_config.read_bytes())

    def test_an_xdg_excludes_file_does_not_hide_a_file_from_setup(self) -> None:
        # git reads $XDG_CONFIG_HOME/git/config, so a caller's
        # core.excludesFile there could hide a file from `git add --all`.
        root = self.temporary_directory()
        excludes = root / "excludes"
        excludes.write_text("data.txt\n", encoding="utf-8")
        xdg = root / "xdg"
        (xdg / "git").mkdir(parents=True)
        (xdg / "git" / "config").write_text(
            f"[core]\n\texcludesFile = {excludes}\n", encoding="utf-8"
        )
        home = root / "control-home"
        home.mkdir()
        control = root / "control"
        control.mkdir()
        _init_repository(control)
        (control / "data.txt").write_text("data\n", encoding="utf-8")
        control_environment = rehearsal.without_untrusted_variables(
            {**os.environ, "HOME": str(home)}
        )
        # without_untrusted_variables strips XDG_CONFIG_HOME, so the
        # control re-adds it: this run must see the caller's
        # configuration for the premise to hold.
        control_environment["XDG_CONFIG_HOME"] = str(xdg)
        result = subprocess.run(
            ["git", "add", "--all"],
            cwd=str(control),
            env=control_environment,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("data.txt", _git(control, "ls-files").stdout.splitlines())

        source, _head = self._source()
        (source / "data.txt").write_text("data\n", encoding="utf-8")
        with mock.patch.dict(
            os.environ, {"XDG_CONFIG_HOME": str(xdg), "HOME": str(home)}
        ):
            copy = self._prepare(source)
        self.assertIn("data.txt", _git(copy, "ls-files").stdout.splitlines())

    def test_a_local_include_does_not_reach_the_copy(self) -> None:
        root = self.temporary_directory()
        marker = root / "hook-ran"
        config, _hooks = self._hook_configuration(root, marker)
        source, _head = self._source()
        _git(source, "config", "include.path", str(config))
        copy = self._prepare(source)
        self.assertFalse(marker.exists())
        self.assertNotEqual(
            0, _git_result(copy, "config", "--get", "include.path").returncode
        )
        self.assertNotEqual(
            0, _git_result(copy, "config", "--get", "core.hooksPath").returncode
        )


class RunLoopTests(TemporaryDirectoryTestCase):
    """The run loop must run twice, in order, with distinct homes."""

    def _run_loop(
        self,
        gate_exit_codes: tuple[int, ...] = (0, 0),
        *,
        expect_error: bool = False,
    ) -> tuple[list[str], list[dict[str, str]], list[bool]]:
        root = self.temporary_directory() / "work"
        root.mkdir()
        repository = root / "repository"
        repository.mkdir()
        minimal_bin = root / "bin"
        minimal_bin.mkdir()
        python3 = root / "python3"
        pre_commit = root / "pre-commit"
        events: list[str] = []
        environments: list[dict[str, str]] = []
        quiet_values: list[bool] = []
        exit_codes = list(gate_exit_codes)

        def verifier(
            _repo: Path, _bin: Path, _environment: object, **_kwargs: object
        ) -> None:
            events.append("verify")

        def controls(
            _root: Path, _python3: Path, _environment: object, **_kwargs: object
        ) -> None:
            events.append("controls")

        def empty(_directory: Path) -> None:
            events.append("empty")

        def gate(
            _pre_commit: Path,
            _repo: Path,
            environment: object,
            _log: Path,
            *,
            quiet: bool,
        ) -> int:
            environments.append(dict(environment))
            quiet_values.append(quiet)
            events.append("gate")
            return exit_codes.pop(0)

        def skip(_log: Path) -> None:
            events.append("skip")

        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output):
                rehearsal._run_both_environments(
                    pre_commit,
                    python3,
                    repository,
                    minimal_bin,
                    root,
                    {"INHERITED": "value"},
                    hooks_directory=root / "empty-hooks",
                    quiet=True,
                    gate_runner=gate,
                    environment_verifier=verifier,
                    control_verifier=controls,
                    skip_checker=skip,
                    empty_directory_checker=empty,
                )
        except rehearsal.RehearsalError:
            if not expect_error:
                raise
        return events, environments, quiet_values

    def test_two_runs_verify_control_empty_gate_and_skip_in_order(self) -> None:
        events, _environments, _quiets = self._run_loop()
        self.assertEqual(
            ["verify", "controls", "empty", "gate", "skip"] * 2,
            events,
        )

    def test_the_first_run_inherits_and_the_second_is_isolated(self) -> None:
        _events, environments, _quiets = self._run_loop()
        self.assertEqual(2, len(environments))
        self.assertIn("INHERITED", environments[0])
        self.assertNotIn("INHERITED", environments[1])
        self.assertEqual(
            set(rehearsal.GATE_ENVIRONMENT_VARIABLES), set(environments[1])
        )

    def test_each_run_gets_a_fresh_empty_home_and_pre_commit_home(self) -> None:
        _events, environments, _quiets = self._run_loop()
        homes = [environment["HOME"] for environment in environments]
        pre_commit_homes = [
            environment["PRE_COMMIT_HOME"] for environment in environments
        ]
        self.assertEqual(2, len(set(homes)))
        self.assertEqual(2, len(set(pre_commit_homes)))
        for path in (*homes, *pre_commit_homes):
            with self.subTest(path=path):
                self.assertTrue(Path(path).is_dir())
                self.assertEqual([], list(Path(path).iterdir()))

    def test_quiet_is_forwarded_to_the_gate_runner(self) -> None:
        _events, _environments, quiets = self._run_loop()
        self.assertEqual([True, True], quiets)

    def test_a_failing_run_stops_before_the_skip_check(self) -> None:
        events, _environments, _quiets = self._run_loop(
            gate_exit_codes=(1, 0), expect_error=True
        )
        self.assertEqual(["verify", "controls", "empty", "gate"], events)


class PositiveControlCommandTests(TemporaryDirectoryTestCase):
    def test_the_controls_issue_the_clone_and_download_commands(self) -> None:
        root = self.temporary_directory() / "controls"
        python3 = Path("/interpreter/python3")
        restricted_environment = {"PATH": "/minimal", "GIT_ALLOW_PROTOCOL": "file"}
        hooks_directory = self.setup_hooks()
        calls: list[tuple[list[str], Path, dict[str, str]]] = []

        def fake_run(
            argv: list[str],
            *,
            cwd: Path,
            environment: dict[str, str],
            setup_home: Path | None = None,
        ) -> subprocess.CompletedProcess[str]:
            calls.append((list(argv), Path(cwd), dict(environment)))
            return subprocess.CompletedProcess(argv, 0, "", "")

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rehearsal.verify_positive_controls(
                root,
                python3,
                restricted_environment,
                hooks_directory=hooks_directory,
                run_command=fake_run,
            )

        prefix = ["git", *rehearsal.hook_neutralizing_arguments(hooks_directory)]
        git_calls: list[list[str]] = []
        for argv, _cwd, _environment in calls:
            if argv[0] != "git":
                continue
            self.assertEqual(prefix, argv[: len(prefix)])
            git_calls.append(argv[len(prefix) :])

        seed = root / "seed" / "repository"
        clones = [argv for argv in git_calls if argv[:1] == ["clone"]]
        self.assertEqual(
            [["clone", f"file://{seed}", str(root / "clone")]],
            clones,
        )
        downloads = [
            argv for argv, _cwd, _environment in calls if argv[1:3] == ["-m", "pip"]
        ]
        self.assertEqual(
            [
                [
                    str(python3),
                    "-m",
                    "pip",
                    "download",
                    "--isolated",
                    "--no-cache-dir",
                    "--index-url",
                    "https://pypi.org/simple",
                    "--no-deps",
                    "--dest",
                    str(root / "pypi"),
                    "iniconfig",
                ]
            ],
            downloads,
        )
        for _argv, _cwd, call_environment in calls:
            self.assertEqual(restricted_environment, call_environment)


class RunGateEnvironmentTests(TemporaryDirectoryTestCase):
    def test_run_gate_strips_the_untrusted_variables(self) -> None:
        # run_gate strips as well, so a caller that passes a raw
        # environment cannot reach the gate's own git commands.
        root = self.temporary_directory()
        recorded = root / "environment.txt"
        pre_commit = root / "pre-commit"
        pre_commit.write_text(
            f"#!{sys.executable}\n"
            "import os\n"
            f"with open({str(recorded)!r}, 'w', encoding='utf-8') as stream:\n"
            "    stream.write('\\n'.join(sorted(os.environ)))\n",
            encoding="utf-8",
        )
        pre_commit.chmod(0o755)
        environment = {
            "PATH": os.environ["PATH"],
            "KEPT": "value",
            "GIT_DIR": "/redirect",
            "GIT_CONFIG": "/config",
            "GIT_CONFIG_GLOBAL": "/config",
            "GIT_CONFIG_KEY_0": "core.hooksPath",
            "GIT_CONFIG_VALUE_0": "/hooks",
            "XDG_CONFIG_HOME": "/caller-xdg",
        }
        exit_code = rehearsal.run_gate(
            pre_commit, root, environment, root / "gate.log", quiet=True
        )
        self.assertEqual(0, exit_code)
        names = set(recorded.read_text(encoding="utf-8").split())
        self.assertIn("KEPT", names)
        for name in (
            "GIT_DIR",
            "GIT_CONFIG",
            "GIT_CONFIG_GLOBAL",
            "GIT_CONFIG_KEY_0",
            "GIT_CONFIG_VALUE_0",
            "XDG_CONFIG_HOME",
        ):
            with self.subTest(name=name):
                self.assertNotIn(name, names)


class ToolchainPathTests(TemporaryDirectoryTestCase):
    def test_a_symlinked_interpreter_is_preserved(self) -> None:
        # A virtual environment's python3 is a symlink to the base
        # interpreter. Resolving it would run the base Python, which is
        # not guaranteed to have pip or the hook dependencies.
        root = self.temporary_directory()
        python_link = root / "python3"
        os.symlink(sys.executable, python_link)
        version = lint_module.FULLSEND_PRE_COMMIT_VERSION
        pre_commit_link = root / "pre-commit"
        pre_commit_link.write_text(
            f"#!/bin/sh\nprintf '%s\\n' 'pre-commit {version}'\n", encoding="utf-8"
        )
        pre_commit_link.chmod(0o755)
        pre_commit, python3 = rehearsal.resolve_toolchain(
            str(pre_commit_link), str(python_link), root / "work"
        )
        self.assertEqual(pre_commit_link.absolute(), pre_commit)
        self.assertEqual(python_link.absolute(), python3)
        self.assertTrue(python3.is_symlink())


class CleanupTests(TemporaryDirectoryTestCase):
    def _work_root(self) -> Path:
        work_root = self.temporary_directory() / "work"
        work_root.mkdir()
        (work_root / "copy").write_text("x", encoding="utf-8")
        return work_root

    def _run_main_with(
        self, error: BaseException, *, exit_code: int | None = None
    ) -> None:
        """Run ``main`` with *error* and assert the work root is removed.

        The removal assertion runs after the expected exception is
        handled, so every caller proves cleanup rather than skipping the
        assertion when ``main`` re-raises.
        """
        work_root = self._work_root()
        with (
            mock.patch.object(rehearsal, "_rehearse", side_effect=error),
            mock.patch.object(
                rehearsal.tempfile, "mkdtemp", return_value=str(work_root)
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            if exit_code is None:
                with self.assertRaises(type(error)):
                    rehearsal.main([])
            else:
                self.assertEqual(exit_code, rehearsal.main([]))
        self.assertFalse(work_root.exists())

    def test_an_unexpected_error_removes_the_copy_and_reraises(self) -> None:
        self._run_main_with(OSError("boom"))

    def test_an_interrupt_removes_the_copy_and_reraises(self) -> None:
        self._run_main_with(KeyboardInterrupt())

    def test_a_configuration_error_removes_the_copy_and_returns_two(self) -> None:
        self._run_main_with(rehearsal.ConfigurationError("bad"), exit_code=2)

    def test_a_rehearsal_error_keeps_the_copy_and_returns_one(self) -> None:
        work_root = self._work_root()
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(
                rehearsal,
                "_rehearse",
                side_effect=rehearsal.RehearsalError("gate failed"),
            ),
            mock.patch.object(
                rehearsal.tempfile, "mkdtemp", return_value=str(work_root)
            ),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(1, rehearsal.main([]))
        self.assertTrue(work_root.exists())
        self.assertIn(f"Rehearsal copy kept at: {work_root}", stderr.getvalue())
        self.assertIn("ERROR: gate failed", stderr.getvalue())
        self.assertIn("::error::gate failed", stdout.getvalue())


class WorkRootLocationTests(TemporaryDirectoryTestCase):
    """The rehearsal copy must not recurse into the checkout."""

    def test_a_work_root_inside_the_checkout_is_a_configuration_error(self) -> None:
        checkout = self.temporary_directory() / "checkout"
        work_root = checkout / "tmp" / "rehearsal"
        work_root.mkdir(parents=True)
        with (
            mock.patch.object(rehearsal, "REPO_ROOT", checkout),
            self.assertRaises(rehearsal.ConfigurationError) as caught,
        ):
            rehearsal._require_work_root_outside_checkout(work_root)
        message = str(caught.exception)
        self.assertIn("inside the checkout", message)
        self.assertIn("TMPDIR", message)

    def test_a_work_root_outside_the_checkout_passes(self) -> None:
        root = self.temporary_directory()
        checkout = root / "checkout"
        checkout.mkdir()
        work_root = root / "tmp" / "rehearsal"
        work_root.mkdir(parents=True)
        with mock.patch.object(rehearsal, "REPO_ROOT", checkout):
            rehearsal._require_work_root_outside_checkout(work_root)


class AllowedSkipHookNameTests(unittest.TestCase):
    """A display-name mismatch fails closed; this guards the assumption.

    The skip predicate parses the display ``name`` that pre-commit
    prints and compares it with the hook id in ``ALLOWED_SKIP_HOOKS``.
    The rehearsal does not parse YAML to
    resolve a name to an id. The gate configuration sets each allowed
    hook's name equal to its id; this test fails if that changes.
    """

    def _hook_names(self) -> dict[str, str]:
        """Return the gate configuration's ``id`` to ``name`` mapping."""
        text = (rehearsal.REPO_ROOT / ".pre-commit-config.yaml").read_text(
            encoding="utf-8"
        )
        names: dict[str, str] = {}
        current_id: str | None = None
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("- id:"):
                current_id = stripped.split(":", 1)[1].strip().strip("\"'")
            elif current_id is not None and stripped.startswith("name:"):
                names[current_id] = stripped.split(":", 1)[1].strip().strip("\"'")
                current_id = None
        return names

    def test_allowed_skip_names_equal_their_ids(self) -> None:
        names = self._hook_names()
        for hook in rehearsal.ALLOWED_SKIP_HOOKS:
            with self.subTest(hook=hook):
                self.assertIn(hook, names)
                self.assertEqual(hook, names[hook])


class VersionPinTests(unittest.TestCase):
    def test_the_fullsend_pin_comes_from_the_lint_wrapper(self) -> None:
        self.assertEqual(
            lint_module.FULLSEND_PRE_COMMIT_VERSION,
            rehearsal.fullsend_pre_commit_version(),
        )

    def test_the_install_command_names_the_pin(self) -> None:
        self.assertIn(
            f"pre-commit=={lint_module.FULLSEND_PRE_COMMIT_VERSION}",
            rehearsal.install_command(),
        )


class GateInvariantPreflightTests(TemporaryDirectoryTestCase):
    """``check_gate_invariant_preflight`` runs the ADR-0005 checker.

    #830: local rehearsal (``python3 scripts/rehearse_gate.py``) and
    ``ci/run.py``'s ``rehearse-gate`` task invoked the invariant checker
    on different code paths, so a direct local run skipped it entirely.

    The ``test-rehearse-gate`` hook uses ``language: python`` with
    ``pyyaml==6.0.4`` in ``additional_dependencies`` (ADR-0005 Decision
    item 1): the hook environment supplies PyYAML for the preflight's
    import of ``scripts/check_gate_invariant.py`` at run time. These
    tests verify that ``check_gate_invariant_preflight`` succeeds on the
    checked-in gate configuration and fails with a diagnostic naming the
    offending hook when given a violating configuration. The module
    itself imports neither that module nor any module that imports
    PyYAML, directly or through ``mock.patch``'s dotted-path form; the
    preflight reaches the checker lazily, inside the function.
    ``RehearsePreflightTests`` below proves ``main`` acts on the result
    through dependency injection, mocking
    ``rehearsal.check_gate_invariant_preflight`` itself rather than the
    module it reaches.
    """

    def test_preflight_passes_on_the_real_gate_configuration(self) -> None:
        # No mocking: proves the real `.pre-commit-config.yaml` satisfies
        # the invariant the preflight now enforces for local rehearsal,
        # and that the import branch in `check_gate_invariant_preflight`
        # resolves in this process's import context.
        self.assertEqual(0, rehearsal.check_gate_invariant_preflight())

    def test_preflight_fails_on_violating_configuration(self) -> None:
        config = self.temporary_directory() / ".pre-commit-config.yaml"
        config.write_text(
            "repos:\n"
            "  - repo: local\n"
            "    hooks:\n"
            "      - id: violating-hook\n"
            "        name: violating-hook\n"
            "        entry: python scripts/test_rehearse_gate.py\n"
            "        language: python\n",
            encoding="utf-8",
        )
        stderr = io.StringIO()
        with (
            contextlib.redirect_stderr(stderr),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            exit_code = rehearsal.check_gate_invariant_preflight(config)
        self.assertEqual(1, exit_code)
        self.assertIn("violating-hook", stderr.getvalue())
        self.assertIn("ERROR:", stderr.getvalue())

    def test_preflight_fails_gracefully_when_pyyaml_is_missing(self) -> None:
        stderr = io.StringIO()
        with (
            _evicted_from_cache("scripts.check_gate_invariant", "check_gate_invariant"),
            _simulate_missing_modules("yaml"),
            contextlib.redirect_stderr(stderr),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            exit_code = rehearsal.check_gate_invariant_preflight()
        self.assertEqual(2, exit_code)
        self.assertIn(
            "ERROR: PyYAML is required to run the gate invariant preflight",
            stderr.getvalue(),
        )
        self.assertIn("--no-invariant", stderr.getvalue())

    def test_preflight_non_yaml_import_error_is_reraised(self) -> None:
        # Masking the checker module (not ``yaml``) simulates a broken
        # import inside ``check_gate_invariant`` or one of its
        # dependencies. The preflight must not misreport this as a
        # missing PyYAML (Item 2).
        with (
            _simulate_missing_modules(
                "scripts.check_gate_invariant", "check_gate_invariant"
            ),
            self.assertRaises(ImportError) as raised,
        ):
            rehearsal.check_gate_invariant_preflight()
        self.assertNotEqual("yaml", getattr(raised.exception, "name", None))


class RehearsePreflightTests(TemporaryDirectoryTestCase):
    """``main`` runs the invariant preflight before any rehearsal copy."""

    def test_a_failing_invariant_check_halts_before_a_temporary_copy(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(
                rehearsal, "check_gate_invariant_preflight", return_value=1
            ) as preflight,
            mock.patch.object(rehearsal.tempfile, "mkdtemp") as mkdtemp,
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            exit_code = rehearsal.main([])
        self.assertEqual(1, exit_code)
        preflight.assert_called_once_with()
        mkdtemp.assert_not_called()
        self.assertIn("gate invariant check failed", stderr.getvalue())
        self.assertIn("::error::", stdout.getvalue())

    def test_a_passing_invariant_check_proceeds_to_rehearsal(self) -> None:
        work_root = self.temporary_directory()
        with (
            mock.patch.object(
                rehearsal, "check_gate_invariant_preflight", return_value=0
            ) as preflight,
            mock.patch.object(rehearsal, "_rehearse", return_value=0) as rehearse,
            mock.patch.object(
                rehearsal.tempfile, "mkdtemp", return_value=str(work_root)
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            exit_code = rehearsal.main([])
        self.assertEqual(0, exit_code)
        preflight.assert_called_once_with()
        rehearse.assert_called_once()

    def test_no_invariant_flag_skips_the_preflight_check(self) -> None:
        work_root = self.temporary_directory()
        with (
            mock.patch.object(rehearsal, "check_gate_invariant_preflight") as preflight,
            mock.patch.object(rehearsal, "_rehearse", return_value=0) as rehearse,
            mock.patch.object(
                rehearsal.tempfile, "mkdtemp", return_value=str(work_root)
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            exit_code = rehearsal.main(["--no-invariant"])
        self.assertEqual(0, exit_code)
        preflight.assert_not_called()
        rehearse.assert_called_once()

    def test_preflight_missing_pyyaml_halts_main_before_temporary_copy(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            _evicted_from_cache("scripts.check_gate_invariant", "check_gate_invariant"),
            _simulate_missing_modules("yaml"),
            mock.patch.object(rehearsal.tempfile, "mkdtemp") as mkdtemp,
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            exit_code = rehearsal.main([])
        # A missing PyYAML is a prerequisite error (2), not a gate
        # invariant failure (1): it must not be reported as one.
        self.assertEqual(2, exit_code)
        mkdtemp.assert_not_called()
        self.assertIn(
            "ERROR: PyYAML is required to run the gate invariant preflight",
            stderr.getvalue(),
        )
        self.assertNotIn("gate invariant check failed", stderr.getvalue())
        self.assertIn("::error::", stdout.getvalue())


class CommandLineTests(TemporaryDirectoryTestCase):
    def test_an_unknown_flag_is_a_usage_error(self) -> None:
        stderr = io.StringIO()
        with (
            contextlib.redirect_stderr(stderr),
            self.assertRaises(SystemExit) as caught,
        ):
            rehearsal.main(["--bogus-flag"])
        self.assertEqual(2, caught.exception.code)

    def test_python_without_pre_commit_is_a_configuration_error(self) -> None:
        self.assertEqual(2, self._run_main(["--python", sys.executable]))

    def test_a_missing_pre_commit_binary_is_a_configuration_error(self) -> None:
        missing = self.temporary_directory() / "pre-commit"
        self.assertEqual(2, self._run_main(["--pre-commit", str(missing)]))

    def test_an_unknown_revision_is_a_configuration_error(self) -> None:
        self.assertEqual(2, self._run_main(["--rev", "not-a-revision"]))

    def _run_main(self, arguments: list[str]) -> int:
        """Run ``main`` with its annotations captured."""
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            return rehearsal.main(arguments)


if __name__ == "__main__":
    unittest.main()
