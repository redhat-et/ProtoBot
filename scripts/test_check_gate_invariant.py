from __future__ import annotations

import ast
import fnmatch
import posixpath
import re
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

try:
    from identify import identify
except ImportError:  # pragma: no cover
    identify = None

if __package__:
    from scripts import check_gate_invariant as checker
else:
    import check_gate_invariant as checker


REPO_ROOT = Path(__file__).resolve().parent.parent

# Type-accurate fallback tags for the coordinator harness target paths used
# by test_verify_harness_digest_hook_triggers_on_coordinator_harness_files,
# keyed by suffix. When ``identify`` is unavailable, resolving all five
# target paths to the single generic set ``{"file", "non-executable",
# "text"}`` omits the "shell", "yaml", and "markdown" tags that the real
# files carry, so a hook-level ``exclude_types: [shell]``,
# ``exclude_types: [yaml]``, or ``exclude_types: [markdown]`` filter
# would silently disable the hook for those paths while
# _assert_hook_fires kept passing (issue #1057).
COORDINATOR_HARNESS_FALLBACK_TAGS: dict[str, frozenset[str]] = {
    ".sh": frozenset({"file", "executable", "text", "shell"}),
    ".yaml": frozenset({"file", "non-executable", "text", "yaml"}),
    ".md": frozenset({"file", "non-executable", "text", "markdown"}),
}

PINNED_PYTHON_HOOKS = (
    "      - id: check-json\n"
    "        entry: check-json\n"
    "        language: python\n"
    '        additional_dependencies: ["pre-commit-hooks==6.0.0"]\n'
    "      - id: check-json5\n"
    "        entry: check-json5\n"
    "        language: python\n"
    '        additional_dependencies: ["json5==0.17.3", "check-json5==3.4.0"]\n'
)
PYGREP_HOOK = (
    "      - id: text-unicode-replacement-char\n"
    '        entry: "\\uFFFD"\n'
    "        language: pygrep\n"
)
WIDGET_CHECKER_HOOK = (
    "      - id: check-widget\n"
    "        entry: python3 scripts/check_widget.py\n"
    "        language: system\n"
)
WIDGET_CHECKER_HOOK_WITH_FLAG = (
    "      - id: check-widget\n"
    "        entry: python3 scripts/check_widget.py --online-if-ci\n"
    "        language: system\n"
)
WIDGET_COMPANION_HOOK = (
    "      - id: test-widget\n"
    "        entry: python3 scripts/test_check_widget.py\n"
    "        language: system\n"
)
# Registers scripts/test_check_adr_amendments.py with its own hook so
# fixtures that write that file purely as a HELPER_CONSUMERS cluster
# member (ADR-0005 Rule 2) still satisfy the test-script registration
# invariant (issue #958), which is unrelated to the trigger-precision
# property those fixtures exercise.
TEST_CHECK_ADR_AMENDMENTS_HOOK = (
    "      - id: test-check-adr-amendments\n"
    "        entry: python3 scripts/test_check_adr_amendments.py\n"
    "        language: system\n"
    "        pass_filenames: false\n"
)
TOOLS_CHECKER_HOOK = (
    "      - id: check-widget\n"
    "        entry: python3 scripts/tools/check_widget.py\n"
    "        language: system\n"
)
TOOLS_COMPANION_HOOK = (
    "      - id: test-widget\n"
    "        entry: python3 scripts/tools/test_check_widget.py\n"
    "        language: system\n"
)
REMOTE_REPO_CONFIG = (
    "repos:\n"
    "  - repo: https://github.com/pre-commit/pre-commit-hooks\n"
    "    rev: v6.0.0\n"
    "    hooks:\n"
    "      - id: check-json\n"
)
PINNED_DEPENDENCIES_LINE = (
    '        additional_dependencies: ["pre-commit-hooks==6.0.0"]\n'
)
STAGES_MANUAL_LINE = "        stages: [manual]\n"
STAGES_WITH_GATE_LINE = "        stages: [pre-commit, manual]\n"
STAGES_EMPTY_LINE = "        stages: []\n"
STDLIB_SCRIPT_SOURCE = (
    "from __future__ import annotations\nimport argparse\nfrom pathlib import Path\n"
)
YAML_IMPORT_SCRIPT_SOURCE = (
    "from __future__ import annotations\nimport os\nimport yaml\n"
)
JSONSCHEMA_FROM_IMPORT_SCRIPT_SOURCE = (
    "from __future__ import annotations\nfrom jsonschema import validate\n"
)
SIBLING_IMPORT_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "import unittest\n"
    "if __package__:\n"
    "    from scripts import helper as checker\n"
    "else:\n"
    "    import helper as checker\n"
)
TRY_REPOSITORY_IMPORT_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "try:\n"
    "    from go_dependency_errors import is_dependency_error\n"
    "except ImportError:\n"
    "    from scripts.go_dependency_errors import is_dependency_error\n"
)
FUNCTION_NESTED_IMPORT_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "import os\n"
    "def run() -> int:\n"
    "    import yaml\n"
    "    return 0\n"
)
SCANNING_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "from pathlib import Path\n"
    "def scan() -> list[Path]:\n"
    "    scripts_dir = Path(__file__).resolve().parent\n"
    '    return sorted(scripts_dir.glob("*.py"))\n'
)
REPO_RELATIVE_SCANNING_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "from pathlib import Path\n"
    'SCRIPTS = Path("scripts")\n'
    "def scan() -> list[Path]:\n"
    '    return sorted(SCRIPTS.glob("*.py"))\n'
)
OUTSIDE_SCANNING_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "from pathlib import Path\n"
    "def scan() -> list[Path]:\n"
    '    docs = Path(__file__).resolve().parent.parent / "docs"\n'
    '    return sorted(docs.glob("*.md"))\n'
)
GLOB_KEYWORD_ARGUMENT_SCRIPT_SOURCES = {
    "pattern keyword": (
        "from __future__ import annotations\n"
        "from pathlib import Path\n"
        "def scan() -> list[Path]:\n"
        "    scripts_dir = Path(__file__).resolve().parent\n"
        '    return sorted(scripts_dir.glob(pattern="*.py"))\n'
    ),
    "case_sensitive keyword": (
        "from __future__ import annotations\n"
        "from pathlib import Path\n"
        "def scan() -> list[Path]:\n"
        "    scripts_dir = Path(__file__).resolve().parent\n"
        '    return sorted(scripts_dir.glob("*.py", case_sensitive=True))\n'
    ),
    "rglob pattern and case_sensitive keywords": (
        "from __future__ import annotations\n"
        "from pathlib import Path\n"
        "def scan() -> list[Path]:\n"
        "    scripts_dir = Path(__file__).resolve().parent\n"
        '    return sorted(scripts_dir.rglob(pattern="*.py", case_sensitive=False))\n'
    ),
}
UNSUPPORTED_GLOB_KEYWORD_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "from pathlib import Path\n"
    "def scan() -> list[Path]:\n"
    "    scripts_dir = Path(__file__).resolve().parent\n"
    '    return sorted(scripts_dir.glob("*.py", recursive=True))\n'
)
CASE_INSENSITIVE_MIXED_CASE_SCANNING_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "from pathlib import Path\n"
    "def scan() -> list[Path]:\n"
    "    scripts_dir = Path(__file__).resolve().parent\n"
    '    return sorted(scripts_dir.glob("*.PY", case_sensitive=False))\n'
)
CASE_INSENSITIVE_RGLOB_MIXED_CASE_SCANNING_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "from pathlib import Path\n"
    "def scan() -> list[Path]:\n"
    "    scripts_dir = Path(__file__).resolve().parent\n"
    '    return sorted(scripts_dir.rglob("*.PY", case_sensitive=False))\n'
)
NON_CONSTANT_CASE_SENSITIVE_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "from pathlib import Path\n"
    "def scan(ignore_case: bool) -> list[Path]:\n"
    "    scripts_dir = Path(__file__).resolve().parent\n"
    '    return sorted(scripts_dir.glob("*.PY", case_sensitive=ignore_case))\n'
)


TWO_FUNCTION_SCANNING_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "from pathlib import Path\n"
    "def scan() -> list[Path]:\n"
    "    scripts_dir = Path(__file__).resolve().parent\n"
    '    return sorted(scripts_dir.glob("*.py"))\n'
    "def read_docs() -> list[Path]:\n"
    '    scripts_dir = Path("docs")\n'
    '    return sorted(scripts_dir.glob("*.md"))\n'
)
REVERSED_TWO_FUNCTION_SCANNING_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "from pathlib import Path\n"
    "def read_docs() -> list[Path]:\n"
    '    scripts_dir = Path("docs")\n'
    '    return sorted(scripts_dir.glob("*.md"))\n'
    "def scan() -> list[Path]:\n"
    "    scripts_dir = Path(__file__).resolve().parent\n"
    '    return sorted(scripts_dir.glob("*.py"))\n'
)
MODULE_GLOB_SCRIPT_SOURCES = {
    "glob.glob": (
        "from __future__ import annotations\n"
        "import glob\n"
        'MATCHES = glob.glob("scripts/*.py")\n'
    ),
    "glob.iglob": (
        "from __future__ import annotations\n"
        "import glob\n"
        'MATCHES = list(glob.iglob("scripts/*.py"))\n'
    ),
    "from glob import glob": (
        "from __future__ import annotations\n"
        "from glob import glob\n"
        'MATCHES = glob("scripts/*.py")\n'
    ),
    "recursive": (
        "from __future__ import annotations\n"
        "import glob\n"
        'MATCHES = glob.glob("scripts/**/*.py", recursive=True)\n'
    ),
}
OUTSIDE_MODULE_GLOB_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "import glob\n"
    'MATCHES = glob.glob("docs/*.md")\n'
)
WIDGET_HELPER_IMPORT_SCRIPT_SOURCE = (
    "from __future__ import annotations\n"
    "if __package__:\n"
    "    from scripts import widget_helper\n"
    "else:\n"
    "    import widget_helper\n"
)


def scanner_hook(files: str | None = None, extra: str = "") -> str:
    """Return one system hook running ``scripts/test_scanner.py``.

    *extra* is appended verbatim for hook-level keys such as
    ``exclude:`` and ``always_run:``.
    """
    block = (
        "      - id: test-scanner\n"
        "        entry: python3 scripts/test_scanner.py\n"
        "        language: system\n"
        "        pass_filenames: false\n"
    )
    if files is not None:
        block += f"        files: '{files}'\n"
    return block + extra


def widget_test_hook(files: str | None = None, extra: str = "") -> str:
    """Return one system hook running ``scripts/test_widget.py``.

    *extra* is appended verbatim for hook-level keys such as
    ``always_run:``. Mirrors ``scanner_hook``, naming the entry script
    ``test_widget.py`` so the trigger-precision tests (Rule 2, issue
    #731) do not collide with the Rule 1 scanner fixtures above.
    """
    block = (
        "      - id: test-widget\n"
        "        entry: python3 scripts/test_widget.py\n"
        "        language: system\n"
        "        pass_filenames: false\n"
    )
    if files is not None:
        block += f"        files: '{files}'\n"
    return block + extra


def gate_config(*hook_blocks: str) -> str:
    """Return one gate configuration whose single repo entry is local."""
    return "repos:\n  - repo: local\n    hooks:\n" + "".join(hook_blocks)


def python_hook(additional_dependencies: str = "") -> str:
    """Return one ``language: python`` hook block with the given fields."""
    block = (
        "      - id: check-json\n        entry: check-json\n        language: python\n"
    )
    if additional_dependencies:
        return block + additional_dependencies
    return block


def system_hook(entry: str) -> str:
    """Return one ``language: system`` hook block with the given entry."""
    return (
        "      - id: check-widget\n"
        f'        entry: "{entry}"\n'
        "        language: system\n"
    )


class CheckConfigTests(unittest.TestCase):
    """Tests for ``check_config`` against temporary gate configurations."""

    def setUp(self) -> None:
        """Create an isolated repository root for each test."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.config_path = self.root / ".pre-commit-config.yaml"

    def write_config(self, yaml_text: str) -> Path:
        """Write the temporary gate configuration and return its path."""
        self.config_path.write_text(yaml_text, encoding="utf-8")
        return self.config_path

    def write_script(self, relative_posix: str, source: str) -> None:
        """Write one script under the temporary repository root."""
        script = self.root / relative_posix
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(source, encoding="utf-8")

    def write_widget_scripts(self, checker_source: str) -> None:
        """Write the widget checker and its companion test script."""
        self.write_script("scripts/check_widget.py", checker_source)
        self.write_script("scripts/test_check_widget.py", STDLIB_SCRIPT_SOURCE)

    def write_tools_scripts(self, checker_source: str) -> None:
        """Write the tools checker and its companion test script."""
        self.write_script("scripts/tools/check_widget.py", checker_source)
        self.write_script("scripts/tools/test_check_widget.py", STDLIB_SCRIPT_SOURCE)

    def run_checker(self) -> checker.GateReport:
        """Check the temporary gate configuration."""
        return checker.check_config(self.config_path, repo_root=self.root)

    def test_valid_configuration_passes(self) -> None:
        """Accept pinned python hooks, a pygrep hook, and a system pair."""
        self.write_config(
            gate_config(
                PINNED_PYTHON_HOOKS,
                PYGREP_HOOK,
                WIDGET_CHECKER_HOOK,
                WIDGET_COMPANION_HOOK,
            )
        )
        self.write_widget_scripts(STDLIB_SCRIPT_SOURCE)

        report = self.run_checker()

        self.assertEqual([], report.diagnostics)
        self.assertEqual(5, report.hooks_checked)

    def test_remote_repository_fails_and_names_the_repo(self) -> None:
        """Reject a remote repository entry and name its URL."""
        self.write_config(REMOTE_REPO_CONFIG)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(2, len(diagnostics))
        remote = [
            diagnostic
            for diagnostic in diagnostics
            if "https://github.com/pre-commit/pre-commit-hooks" in diagnostic
        ]
        self.assertEqual(1, len(remote))
        self.assertTrue(remote[0].startswith("ERROR: "))

    def test_python_hook_without_additional_dependencies_fails(self) -> None:
        """Reject a python hook with missing or empty dependencies."""
        cases = {
            "missing": "",
            "empty list": "        additional_dependencies: []\n",
        }
        for label, additional in cases.items():
            with self.subTest(case=label):
                self.write_config(gate_config(python_hook(additional)))

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("additional_dependencies", diagnostics[0])

    def test_unpinned_dependency_fails(self) -> None:
        """Reject a python dependency that pins no exact version."""
        self.write_config(
            gate_config(python_hook('        additional_dependencies: ["ruff"]\n'))
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("ruff", diagnostics[0])
        self.assertIn("==", diagnostics[0])

    def test_dependency_url_and_git_reference_fail(self) -> None:
        """Reject direct URL and Git reference dependencies."""
        cases = {
            "URL": "https://github.com/psf/requests/archive/v2.31.0.tar.gz",
            "Git reference": (
                "git+https://github.com/psf/requests@v2.31.0#egg=requests==2.31.0"
            ),
        }
        for label, dependency in cases.items():
            with self.subTest(case=label):
                line = f'        additional_dependencies: ["{dependency}"]\n'
                self.write_config(gate_config(python_hook(line)))

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("requests", diagnostics[0])
                self.assertIn("name==version", diagnostics[0])

    def test_system_script_importing_yaml_fails_and_names_module(self) -> None:
        """Reject a gate script that imports a third-party module."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts(YAML_IMPORT_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/check_widget.py", diagnostics[0])

    def test_system_script_from_importing_jsonschema_fails(self) -> None:
        """Reject a third-party module imported with ``from``."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts(JSONSCHEMA_FROM_IMPORT_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("jsonschema", diagnostics[0])
        self.assertIn("scripts/check_widget.py", diagnostics[0])

    def test_system_script_conditional_sibling_import_passes(self) -> None:
        """Allow the repository sibling-import pattern under ``if __package__:``."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts(SIBLING_IMPORT_SCRIPT_SOURCE)
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        report = self.run_checker()

        self.assertEqual([], report.diagnostics)

    def test_system_script_try_import_of_repository_module_passes(self) -> None:
        """Allow a ``try:`` import of a module under ``scripts/``."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts(TRY_REPOSITORY_IMPORT_SCRIPT_SOURCE)
        self.write_script("scripts/go_dependency_errors.py", STDLIB_SCRIPT_SOURCE)

        report = self.run_checker()

        self.assertEqual([], report.diagnostics)

    def test_system_script_function_nested_import_fails(self) -> None:
        """Reject a third-party module imported inside a function."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts(FUNCTION_NESTED_IMPORT_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/check_widget.py", diagnostics[0])

    def test_system_script_try_import_of_third_party_fails(self) -> None:
        """Reject a third-party import in a ``try``, whatever the handler."""
        sources = {
            "ImportError handler": (
                "from __future__ import annotations\n"
                "try:\n"
                "    import yaml\n"
                "except ImportError:\n"
                "    yaml = None\n"
            ),
            "Exception handler": (
                "from __future__ import annotations\n"
                "try:\n"
                "    import yaml\n"
                "except Exception:\n"
                "    yaml = None\n"
            ),
            "bare except handler": (
                "from __future__ import annotations\n"
                "try:\n"
                "    import yaml\n"
                "except:\n"
                "    yaml = None\n"
            ),
            "tuple handler with ImportError": (
                "from __future__ import annotations\n"
                "try:\n"
                "    import yaml\n"
                "except (ImportError, ValueError):\n"
                "    yaml = None\n"
            ),
            "nested try": (
                "from __future__ import annotations\n"
                "try:\n"
                "    try:\n"
                "        import yaml\n"
                "    except ValueError:\n"
                "        yaml = None\n"
                "except ImportError:\n"
                "    yaml = None\n"
            ),
            "function-nested guarded import": (
                "from __future__ import annotations\n"
                "def run() -> int:\n"
                "    try:\n"
                "        import yaml\n"
                "    except ImportError:\n"
                "        return 1\n"
                "    return 0\n"
            ),
            "unrelated handler": (
                "from __future__ import annotations\n"
                "try:\n"
                "    import yaml\n"
                "except ValueError:\n"
                "    yaml = None\n"
            ),
            "try else body": (
                "from __future__ import annotations\n"
                "try:\n"
                "    pass\n"
                "except ImportError:\n"
                "    pass\n"
                "else:\n"
                "    import yaml\n"
            ),
            "try finally body": (
                "from __future__ import annotations\n"
                "try:\n"
                "    pass\n"
                "except ImportError:\n"
                "    pass\n"
                "finally:\n"
                "    import yaml\n"
            ),
        }
        for label, source in sources.items():
            with self.subTest(case=label):
                self.write_config(
                    gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK)
                )
                self.write_widget_scripts(source)

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("yaml", diagnostics[0])
                self.assertIn("scripts/check_widget.py", diagnostics[0])

    def test_transitive_third_party_import_fails(self) -> None:
        """Reject a third-party import inside an imported repository module."""
        sources = {
            "bare import": "import helper\n",
            "scripts package import": "from scripts import helper\n",
        }
        for label, checker_source in sources.items():
            with self.subTest(case=label):
                self.write_config(
                    gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK)
                )
                self.write_widget_scripts(checker_source)
                self.write_script("scripts/helper.py", "import yaml\n")

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("yaml", diagnostics[0])
                self.assertIn("scripts/helper.py", diagnostics[0])
                self.assertIn("scripts/check_widget.py", diagnostics[0])

    def test_circular_repository_import_stays_bounded(self) -> None:
        """Stay bounded when repository modules import each other."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script("scripts/helper.py", "import check_widget\n")

        report = self.run_checker()

        self.assertEqual([], report.diagnostics)

    def test_transitive_package_child_import_fails(self) -> None:
        """Reject a third-party import in a package submodule."""
        sources = {
            "dotted import": "import pkg.child\n",
            "from import": "from pkg import child\n",
        }
        for label, checker_source in sources.items():
            with self.subTest(case=label):
                self.write_config(
                    gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK)
                )
                self.write_widget_scripts(checker_source)
                self.write_script("scripts/pkg/__init__.py", "")
                self.write_script("scripts/pkg/child.py", "import yaml\n")

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("yaml", diagnostics[0])
                self.assertIn("scripts/pkg/__init__.py", diagnostics[0])
                self.assertIn("scripts/pkg/child.py", diagnostics[0])

    def test_repository_module_class_body_import_fails(self) -> None:
        """Reject a third-party import in a repository module class body."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script("scripts/helper.py", "class Settings:\n    import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_repository_module_class_body_guarded_import_fails(self) -> None:
        """Reject a guarded import inside a repository module class body."""
        guarded_source = (
            "class Settings:\n"
            "    try:\n"
            "        import yaml\n"
            "    except ImportError:\n"
            "        yaml = None\n"
        )
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script("scripts/helper.py", guarded_source)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_reached_module_undecodable_file_fails_closed(self) -> None:
        """Reject a reached module the scan cannot read or parse (issue #855).

        ``_scan_repository_file`` previously stopped silently when
        ``_parse_repository_module`` returned ``None`` for a reached
        module, hiding any import the unreadable file made -- including
        a disallowed third-party import -- instead of reporting a
        violation.
        """
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)
        (self.root / "scripts" / "helper.py").write_bytes(b"\xff\xfe\x00\x00")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/helper.py", diagnostics[0])
        self.assertEqual(1, diagnostics[0].count("scripts/helper.py"))
        self.assertNotIn("through", diagnostics[0])
        self.assertIn("cannot be read or parsed", diagnostics[0])
        self.assertIn("UnicodeDecodeError", diagnostics[0])

    def test_reached_module_unparseable_file_fails_closed(self) -> None:
        """Reject a reached module with a syntax error (issue #855)."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script("scripts/helper.py", "def (:\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/helper.py", diagnostics[0])
        self.assertEqual(1, diagnostics[0].count("scripts/helper.py"))
        self.assertNotIn("through", diagnostics[0])
        self.assertIn("cannot be read or parsed", diagnostics[0])
        self.assertIn("SyntaxError", diagnostics[0])

    def test_reached_module_undecodable_file_indirect_reachability_reports_chain(
        self,
    ) -> None:
        """Report intermediate chain without duplicating the unreadable file."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script("scripts/helper.py", "import deep\n")
        self.write_script("scripts/deep.py", STDLIB_SCRIPT_SOURCE)
        (self.root / "scripts" / "deep.py").write_bytes(b"\xff\xfe\x00\x00")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertEqual(1, diagnostics[0].count("scripts/deep.py"))
        self.assertEqual(1, diagnostics[0].count("scripts/helper.py"))
        self.assertIn('through "scripts/helper.py"', diagnostics[0])
        self.assertIn('reaches "scripts/deep.py"', diagnostics[0])

    def test_repository_module_function_nested_import_fails(self) -> None:
        """Reject an unallowlisted function-nested import in a repository module.

        ADR-0005 item 1 amendment (issue #854): a reached module's
        function and method bodies are scanned the same way its module
        scope is, so a deferred third-party import is a violation like
        any other unless the file is registered in
        ``ALLOWED_DEFERRED_IMPORTS``.
        """
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script("scripts/helper.py", "def load():\n    import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_repository_module_function_nested_import_allowlisted_passes(self) -> None:
        """Allow a function-nested import registered in ALLOWED_DEFERRED_IMPORTS."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script("scripts/helper.py", "def load():\n    import yaml\n")

        with unittest.mock.patch.dict(
            checker.ALLOWED_DEFERRED_IMPORTS,
            {"scripts/helper.py": {"yaml"}},
        ):
            diagnostics = self.run_checker().diagnostics

        self.assertEqual([], diagnostics)

    def test_repository_module_method_nested_import_fails(self) -> None:
        """Reject an unallowlisted method-nested import in a repository module."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script(
            "scripts/helper.py",
            "class Loader:\n    def load(self):\n        import yaml\n",
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_reached_module_bare_sibling_import_falls_back_to_entry_base(self) -> None:
        """Resolve a reached module's bare sibling import against the entry's base.

        The interpreter sets ``sys.path[0]`` once, to the entry
        script's own directory, for the life of the process: a module
        reached through a ``scripts.``-prefixed import (base "") can
        still resolve a bare import of a sibling script the way it
        would at runtime, mirroring ``scripts/ci.py``'s
        ``try: import git_base`` / ``except ImportError: from scripts
        import git_base`` pattern (ADR-0005 item 1 amendment, issue
        #854).
        """
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("from scripts import helper\n")
        self.write_script(
            "scripts/helper.py",
            "try:\n    import sibling\nexcept ImportError:\n"
            "    from scripts import sibling\n",
        )
        self.write_script("scripts/sibling.py", STDLIB_SCRIPT_SOURCE)

        report = self.run_checker()

        self.assertEqual([], report.diagnostics)

    def test_reached_module_bare_import_without_entry_base_match_fails(self) -> None:
        """Reject a reached module's bare import that no base resolves.

        The entry-base fallback must not mask a genuine third-party
        import: ``phantom`` resolves against neither the importing
        file's own base nor the entry script's base.
        """
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("from scripts import helper\n")
        self.write_script("scripts/helper.py", "import phantom\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("phantom", diagnostics[0])
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_function_scoped_import_recurses_into_the_reached_module(self) -> None:
        """A function-scoped import of a repository module still recurses into it.

        Closing the function-scope loophole (ADR-0005 item 1 amendment,
        issue #854) requires scanning the modules a deferred import
        reaches, not only the deferred import statement itself:
        otherwise a second hop, inside the reached module, could hide a
        third-party import the same way the first hop did before this
        fix.
        """
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script(
            "scripts/helper.py",
            "def run():\n    from scripts.deep import value\n    return value\n",
        )
        self.write_script("scripts/deep.py", "import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/deep.py", diagnostics[0])

    def test_function_scoped_import_recursion_allowlisted_passes(self) -> None:
        """Allow the second hop's import when the reached module is allowlisted."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script(
            "scripts/helper.py",
            "def run():\n    from scripts.deep import value\n    return value\n",
        )
        self.write_script("scripts/deep.py", "import yaml\n")

        with unittest.mock.patch.dict(
            checker.ALLOWED_DEFERRED_IMPORTS, {"scripts/deep.py": {"yaml"}}
        ):
            diagnostics = self.run_checker().diagnostics

        self.assertEqual([], diagnostics)

    def test_repository_module_guarded_import_fails(self) -> None:
        """Reject a guarded third-party import inside an imported module."""
        guarded_source = "try:\n    import yaml\nexcept ImportError:\n    yaml = None\n"
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import helper\n")
        self.write_script("scripts/helper.py", guarded_source)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_relative_import_resolves_and_scans_helper(self) -> None:
        """Resolve a relative import against the importing package."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import pkg.child\n")
        self.write_script("scripts/pkg/__init__.py", "")
        self.write_script("scripts/pkg/child.py", "from . import helper\n")
        self.write_script("scripts/pkg/helper.py", "import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/pkg/helper.py", diagnostics[0])

    def test_relative_import_forms_resolve(self) -> None:
        """Resolve each relative import form against the right package."""
        sources = {
            "from . import helper": "from . import helper\n",
            "from .helper import value": "from .helper import value\n",
        }
        for label, child_source in sources.items():
            with self.subTest(case=label):
                self.write_config(
                    gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK)
                )
                self.write_widget_scripts("import pkg.child\n")
                self.write_script("scripts/pkg/__init__.py", "")
                self.write_script("scripts/pkg/child.py", child_source)
                self.write_script("scripts/pkg/helper.py", "import os\n")

                self.assertEqual([], self.run_checker().diagnostics)

    def test_relative_import_bound_name_passes(self) -> None:
        """Allow a relative name the package initializer binds."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import pkg.child\n")
        self.write_script("scripts/pkg/__init__.py", "helper = None\n")
        self.write_script("scripts/pkg/child.py", "from . import helper\n")

        report = self.run_checker()

        self.assertEqual([], report.diagnostics)

    def test_relative_import_parent_package_sibling_resolves(self) -> None:
        """Resolve ``from ..sibling`` inside ``pkg.sub.child`` to ``pkg.sibling``."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import pkg.sub.child\n")
        self.write_script("scripts/pkg/__init__.py", "")
        self.write_script("scripts/pkg/sub/__init__.py", "")
        self.write_script("scripts/pkg/sub/child.py", "from ..sibling import value\n")
        self.write_script("scripts/pkg/sibling.py", "import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/pkg/sibling.py", diagnostics[0])

    def test_relative_import_above_top_level_fails(self) -> None:
        """Reject a relative import that goes above the top-level package."""
        sources = {
            "two dots in pkg.child": "from ..other import value\n",
            "three dots in pkg.child": "from ... import value\n",
        }
        for label, child_source in sources.items():
            with self.subTest(case=label):
                self.write_config(
                    gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK)
                )
                self.write_widget_scripts("import pkg.child\n")
                self.write_script("scripts/pkg/__init__.py", "")
                self.write_script("scripts/pkg/child.py", child_source)
                self.write_script("scripts/other.py", "import os\n")

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("above the top-level package", diagnostics[0])

    def test_relative_import_missing_target_fails(self) -> None:
        """Reject a relative import that resolves to no repository file."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import pkg.child\n")
        self.write_script("scripts/pkg/__init__.py", "")
        self.write_script("scripts/pkg/child.py", "from . import missing_helper\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("missing_helper", diagnostics[0])
        self.assertIn("no repository file", diagnostics[0])

    def test_relative_import_unbound_submodule_fails(self) -> None:
        """Scan the submodule a relative ``from`` import names."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import pkg.outer\n")
        self.write_script("scripts/pkg/__init__.py", "")
        self.write_script("scripts/pkg/outer.py", "from .child import bad\n")
        self.write_script("scripts/pkg/child/__init__.py", "")
        self.write_script("scripts/pkg/child/bad.py", "import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/pkg/child/bad.py", diagnostics[0])

    def test_relative_import_bound_submodule_passes(self) -> None:
        """Do not scan a submodule the package initializer binds."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import pkg.outer\n")
        self.write_script("scripts/pkg/__init__.py", "")
        self.write_script("scripts/pkg/outer.py", "from .child import bad\n")
        self.write_script("scripts/pkg/child/__init__.py", "bad = None\n")
        self.write_script("scripts/pkg/child/bad.py", "import yaml\n")

        report = self.run_checker()

        self.assertEqual([], report.diagnostics)

    def test_relative_import_namespace_target_fails(self) -> None:
        """Scan a submodule below a relative namespace-package target."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("import pkg.outer\n")
        self.write_script("scripts/pkg/__init__.py", "")
        self.write_script("scripts/pkg/outer.py", "from .child import bad\n")
        self.write_script("scripts/pkg/child/bad.py", "import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/pkg/child/bad.py", diagnostics[0])

    def test_from_import_of_bound_name_skips_submodule(self) -> None:
        """Treat a name the package initializer binds as an attribute."""
        initializers = {
            "assignment": "child = None\n",
            "annotated assignment": "child: int = None\n",
            "function": "def child():\n    return 1\n",
            "class": "class child:\n    pass\n",
            "import alias": "import os as child\n",
        }
        for label, initializer in initializers.items():
            with self.subTest(case=label):
                self.write_config(
                    gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK)
                )
                self.write_widget_scripts("from pkg import child\n")
                self.write_script("scripts/pkg/__init__.py", initializer)
                self.write_script("scripts/pkg/child.py", "import yaml\n")

                self.assertEqual([], self.run_checker().diagnostics)

    def test_from_import_of_unbound_name_loads_submodule(self) -> None:
        """Scan the submodule that a package initializer does not bind."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("from pkg import child\n")
        self.write_script("scripts/pkg/__init__.py", "other = None\n")
        self.write_script("scripts/pkg/child.py", "import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/pkg/child.py", diagnostics[0])

    def test_from_import_of_bare_annotation_loads_submodule(self) -> None:
        """Scan the submodule that a bare annotation leaves unbound.

        ``child: int`` records an annotation without binding the name,
        so ``from pkg import child`` still loads ``pkg.child``.
        """
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("from pkg import child\n")
        self.write_script("scripts/pkg/__init__.py", "child: int\n")
        self.write_script("scripts/pkg/child.py", "import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/pkg/child.py", diagnostics[0])

    def test_from_import_of_class_body_annotation_loads_submodule(self) -> None:
        """Scan the submodule that a class-body annotation leaves unbound.

        An annotated assignment with a value in a class body binds a
        class attribute, not a module name, so ``from pkg import
        child`` still loads ``pkg.child``.
        """
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts("from pkg import child\n")
        initializer = "class Settings:\n    child: int = None\n"
        self.write_script("scripts/pkg/__init__.py", initializer)
        self.write_script("scripts/pkg/child.py", "import yaml\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/pkg/child.py", diagnostics[0])

    def test_package_initializer_wins_over_module_file(self) -> None:
        """Load the package initializer before a same-named module file."""
        cases = {
            "initializer is loaded": ("import os\n", "import yaml\n", False),
            "module file is not loaded": ("import yaml\n", "import os\n", True),
        }
        for label, (initializer, module_source, fails) in cases.items():
            with self.subTest(case=label):
                self.write_config(
                    gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK)
                )
                self.write_widget_scripts("import pkg\n")
                self.write_script("scripts/pkg/__init__.py", initializer)
                self.write_script("scripts/pkg.py", module_source)

                diagnostics = self.run_checker().diagnostics

                if fails:
                    self.assertEqual(1, len(diagnostics))
                    self.assertIn("yaml", diagnostics[0])
                    self.assertIn("scripts/pkg/__init__.py", diagnostics[0])
                else:
                    self.assertEqual([], diagnostics)

    def test_namespace_package_child_resolves(self) -> None:
        """Resolve a submodule through a package without an initializer."""
        sources = {
            "dotted import": "import pkg.child\n",
            "from import": "from pkg import child\n",
        }
        for label, checker_source in sources.items():
            with self.subTest(case=label):
                self.write_config(
                    gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK)
                )
                self.write_widget_scripts(checker_source)
                self.write_script("scripts/pkg/child.py", "import yaml\n")

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("yaml", diagnostics[0])
                self.assertIn("scripts/pkg/child.py", diagnostics[0])

    def test_entry_directory_resolves_bare_import_first(self) -> None:
        """Resolve a bare import from the entry script's directory first."""
        self.write_config(gate_config(TOOLS_CHECKER_HOOK, TOOLS_COMPANION_HOOK))
        self.write_tools_scripts("import helper\n")
        self.write_script("scripts/tools/helper.py", "import yaml\n")
        self.write_script("scripts/helper.py", "import os\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("yaml", diagnostics[0])
        self.assertIn("scripts/tools/helper.py", diagnostics[0])
        self.assertNotIn("scripts/helper.py", diagnostics[0])

    def test_bare_import_outside_entry_directory_fails(self) -> None:
        """Reject a bare import that only scripts/ would satisfy."""
        self.write_config(gate_config(TOOLS_CHECKER_HOOK, TOOLS_COMPANION_HOOK))
        self.write_tools_scripts("import helper\n")
        self.write_script("scripts/helper.py", "import os\n")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("helper", diagnostics[0])
        self.assertIn("outside the standard library and the repository", diagnostics[0])

    def test_system_entry_with_shell_operator_fails(self) -> None:
        """Reject chained commands, pipelines, and command substitution."""
        entries = {
            "chained command": "python3 scripts/check_widget.py && node evil.js",
            "pipeline": "python3 scripts/check_widget.py | tee out.txt",
            "command substitution": "python3 scripts/check_widget.py $(node evil.js)",
        }
        for label, entry in entries.items():
            with self.subTest(case=label):
                self.write_config(gate_config(system_hook(entry)))

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("check-widget", diagnostics[0])
                self.assertIn("python3", diagnostics[0])
                self.assertIn("plain arguments", diagnostics[0])

    def test_system_entry_with_plain_flag_passes(self) -> None:
        """Accept a plain flag argument after the script path."""
        self.write_config(
            gate_config(WIDGET_CHECKER_HOOK_WITH_FLAG, WIDGET_COMPANION_HOOK)
        )
        self.write_widget_scripts(STDLIB_SCRIPT_SOURCE)

        report = self.run_checker()

        self.assertEqual([], report.diagnostics)

    def test_system_entry_without_python3_script_fails(self) -> None:
        """Reject a system entry that does not run a python3 script."""
        self.write_config(gate_config(system_hook("node scripts/check_widget.js")))

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("check-widget", diagnostics[0])
        self.assertIn("python3", diagnostics[0])

    def test_system_entry_with_missing_script_fails(self) -> None:
        """Reject a system entry whose script does not exist."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_script("scripts/test_check_widget.py", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/check_widget.py", diagnostics[0])

    def test_system_entry_with_parent_directory_escape_fails(self) -> None:
        """Reject an entry script that escapes scripts/ with ``..``."""
        self.write_config(gate_config(system_hook("python3 scripts/../outside.py")))
        self.write_script("outside.py", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/../outside.py", diagnostics[0])
        self.assertIn("escapes the scripts/ directory", diagnostics[0])

    def test_system_entry_with_symlink_escape_fails(self) -> None:
        """Reject a symlink under scripts/ that points outside the tree."""
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "outside.py"
        target.write_text(STDLIB_SCRIPT_SOURCE, encoding="utf-8")
        self.write_config(gate_config(system_hook("python3 scripts/escape.py")))
        link = self.root / "scripts" / "escape.py"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/escape.py", diagnostics[0])
        self.assertIn("escapes the scripts/ directory", diagnostics[0])

    def test_node_language_hook_fails(self) -> None:
        """Reject a hook whose language is not allowed in the gate."""
        hook = (
            "      - id: prettier\n"
            "        entry: prettier --write\n"
            "        language: node\n"
        )
        self.write_config(gate_config(hook))

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn('"node"', diagnostics[0])
        self.assertIn("python", diagnostics[0])

    def test_hook_without_id_fails(self) -> None:
        """Reject a hook that sets no id."""
        hook = "      - entry: check-json\n        language: pygrep\n"
        self.write_config(gate_config(hook))

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn('must set an "id"', diagnostics[0])

    def test_hook_without_language_fails(self) -> None:
        """Reject a hook that sets no language."""
        hook = "      - id: check-json\n        entry: check-json\n"
        self.write_config(gate_config(hook))

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("must set a language", diagnostics[0])

    def test_hook_stages_without_pre_commit_fails(self) -> None:
        """Reject a hook whose stages list omits the pre-commit stage."""
        self.write_config(
            gate_config(python_hook(PINNED_DEPENDENCIES_LINE) + STAGES_MANUAL_LINE)
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("check-json", diagnostics[0])
        self.assertIn("pre-commit", diagnostics[0])
        self.assertIn("cannot be rehearsed", diagnostics[0])

    def test_hook_stages_with_pre_commit_passes(self) -> None:
        """Accept a hook whose stages list contains the pre-commit stage."""
        self.write_config(
            gate_config(python_hook(PINNED_DEPENDENCIES_LINE) + STAGES_WITH_GATE_LINE)
        )

        self.assertEqual([], self.run_checker().diagnostics)

    def test_hook_stages_empty_fails(self) -> None:
        """Reject a hook whose stages list is explicitly empty.

        Unlike the CI configuration's ``_hook_runs_gate_stage`` fallback
        (issue #1063), the gate configuration's own ``_check_hook_stages``
        stays stricter: an empty ``stages: []`` list does not contain the
        pre-commit stage, so it is rejected here like any other list that
        omits it.
        """
        self.write_config(
            gate_config(python_hook(PINNED_DEPENDENCIES_LINE) + STAGES_EMPTY_LINE)
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("check-json", diagnostics[0])
        self.assertIn("pre-commit", diagnostics[0])
        self.assertIn("cannot be rehearsed", diagnostics[0])
        self.assertNotIn("has no gate hook", diagnostics[0])

    def test_hook_without_stages_passes(self) -> None:
        """Accept a hook that sets no stages list."""
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))

        self.assertEqual([], self.run_checker().diagnostics)

    def test_default_stages_without_pre_commit_fails(self) -> None:
        """Reject a default_stages list without the pre-commit stage."""
        self.write_config(
            "default_stages: [manual]\n"
            + gate_config(python_hook(PINNED_DEPENDENCIES_LINE))
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("default_stages", diagnostics[0])
        self.assertIn("pre-commit", diagnostics[0])

    def test_default_stages_with_pre_commit_passes(self) -> None:
        """Accept a default_stages list with the pre-commit stage."""
        self.write_config(
            "default_stages: [pre-commit]\n"
            + gate_config(python_hook(PINNED_DEPENDENCIES_LINE))
        )

        self.assertEqual([], self.run_checker().diagnostics)

    def test_checker_without_companion_test_hook_fails(self) -> None:
        """Reject a gate checker that has no companion test hook."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK))
        self.write_script("scripts/check_widget.py", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("check-widget", diagnostics[0])
        self.assertIn("scripts/test_check_widget.py", diagnostics[0])

    def test_checker_with_uncanonical_companion_test_hook_id_fails(self) -> None:
        """Reject a companion test hook whose id does not match test-<subject>."""
        uncanonical_companion = (
            "      - id: test-check-widget\n"
            "        entry: python3 scripts/test_check_widget.py\n"
            "        language: system\n"
        )
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, uncanonical_companion))
        self.write_widget_scripts(STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("check-widget", diagnostics[0])
        self.assertIn(
            'companion test hook has id "test-check-widget", expected "test-widget"',
            diagnostics[0],
        )

    def test_checker_with_arbitrary_companion_test_hook_id_fails(self) -> None:
        """Reject a companion test hook whose id is an unrelated string."""
        wrong_name_companion = (
            "      - id: wrong-name\n"
            "        entry: python3 scripts/test_check_widget.py\n"
            "        language: system\n"
        )
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, wrong_name_companion))
        self.write_widget_scripts(STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("check-widget", diagnostics[0])
        self.assertIn(
            'companion test hook has id "wrong-name", expected "test-widget"',
            diagnostics[0],
        )

    def test_checker_with_canonical_companion_test_hook_id_passes(self) -> None:
        """Accept a companion test hook whose id matches test-<subject>."""
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, WIDGET_COMPANION_HOOK))
        self.write_widget_scripts(STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_checker_with_companion_hook_missing_id_reports_once(self) -> None:
        """Report missing id on companion hook once without companion-id mismatch."""
        companion_missing_id = (
            "      - entry: python3 scripts/test_check_widget.py\n"
            "        language: system\n"
        )
        self.write_config(gate_config(WIDGET_CHECKER_HOOK, companion_missing_id))
        self.write_widget_scripts(STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn('must set an "id"', diagnostics[0])

    def test_hook_files_pattern_must_cover_globbed_scripts(self) -> None:
        """Reject a files regex that misses a script the entry globs."""
        self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
        self.write_script("scripts/test_scanner.py", SCANNING_SCRIPT_SOURCE)
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("test-scanner", diagnostics[0])
        self.assertIn("scripts/test_scanner.py", diagnostics[0])
        self.assertIn('"*.py"', diagnostics[0])

    def test_hook_files_pattern_covering_globbed_scripts_passes(self) -> None:
        """Accept a files regex that matches every script the entry globs."""
        self.write_config(gate_config(scanner_hook(r"^scripts/[^/]+\.py$")))
        self.write_script("scripts/test_scanner.py", SCANNING_SCRIPT_SOURCE)
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_hook_without_files_pattern_covers_every_script(self) -> None:
        """Treat a missing files key as matching every path."""
        self.write_config(gate_config(scanner_hook()))
        self.write_script("scripts/test_scanner.py", SCANNING_SCRIPT_SOURCE)
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_repo_relative_scripts_alias_is_detected(self) -> None:
        """Detect a glob through an alias bound to ``Path("scripts")``."""
        self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
        self.write_script(
            "scripts/test_scanner.py", REPO_RELATIVE_SCANNING_SCRIPT_SOURCE
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("test-scanner", diagnostics[0])
        self.assertIn("scripts/test_scanner.py", diagnostics[0])

    def test_scan_outside_scripts_is_ignored(self) -> None:
        """Ignore a glob of a directory outside ``scripts/``."""
        self.write_config(gate_config(scanner_hook(r"^docs/decisions/.*\.md$")))
        self.write_script("scripts/test_scanner.py", OUTSIDE_SCANNING_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def write_excluded_scan_fixture(self, hook: str, config_prefix: str = "") -> None:
        """Write a scanner whose files: regex covers all, minus exclusions."""
        self.write_config(config_prefix + gate_config(hook))
        self.write_script("scripts/test_scanner.py", SCANNING_SCRIPT_SOURCE)
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

    def test_hook_exclude_of_globbed_script_fails(self) -> None:
        """Reject a hook-level exclude that skips a script the entry globs."""
        self.write_excluded_scan_fixture(
            scanner_hook(
                r"^scripts/[^/]+\.py$",
                "        exclude: '^scripts/helper\\.py$'\n",
            )
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("test-scanner", diagnostics[0])
        self.assertIn("scripts/helper.py", diagnostics[0])
        self.assertNotIn("scripts/test_scanner.py", diagnostics[0].split("which")[0])

    def test_top_level_exclude_of_globbed_script_fails(self) -> None:
        """Reject a top-level exclude that skips a script the entry globs."""
        self.write_excluded_scan_fixture(
            scanner_hook(r"^scripts/[^/]+\.py$"),
            config_prefix="exclude: '^scripts/helper\\.py$'\n",
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("test-scanner", diagnostics[0])
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_top_level_files_must_also_cover_globbed_scripts(self) -> None:
        """Reject a top-level files: regex that narrows the hook's coverage."""
        self.write_excluded_scan_fixture(
            scanner_hook(r"^scripts/[^/]+\.py$"),
            config_prefix="files: '^scripts/test_scanner\\.py$'\n",
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_exclude_of_unscanned_path_passes(self) -> None:
        """Accept an exclude that skips only paths the entry never globs."""
        self.write_excluded_scan_fixture(
            scanner_hook(
                r"^scripts/[^/]+\.py$",
                "        exclude: '^docs/'\n",
            ),
            config_prefix="exclude: '^vendor/'\n",
        )

        self.assertEqual([], self.run_checker().diagnostics)

    def test_always_run_covers_a_narrow_files_regex(self) -> None:
        """Accept always_run: true even when the files: regex misses scripts."""
        self.write_excluded_scan_fixture(
            scanner_hook(r"^scripts/foo\.py$", "        always_run: true\n")
        )

        self.assertEqual([], self.run_checker().diagnostics)

    def test_always_run_false_does_not_cover_a_narrow_files_regex(self) -> None:
        """Reject a narrow files: regex when always_run is not true."""
        self.write_excluded_scan_fixture(
            scanner_hook(r"^scripts/foo\.py$", "        always_run: false\n")
        )

        self.assertEqual(1, len(self.run_checker().diagnostics))

    def test_invalid_exclude_regex_fails(self) -> None:
        """Report an exclude regex that does not compile."""
        self.write_excluded_scan_fixture(
            scanner_hook(None, "        exclude: '('\n"),
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("exclude is not a valid", diagnostics[0])

    def test_alias_rebound_in_another_function_still_detected(self) -> None:
        """Detect a scan when another function rebinds the alias elsewhere."""
        cases = {
            "scan first": TWO_FUNCTION_SCANNING_SCRIPT_SOURCE,
            "scan last": REVERSED_TWO_FUNCTION_SCANNING_SCRIPT_SOURCE,
        }
        for label, source in cases.items():
            with self.subTest(case=label):
                self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
                self.write_script("scripts/test_scanner.py", source)

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("test-scanner", diagnostics[0])
                self.assertIn('"*.py"', diagnostics[0])

    def test_alias_rebound_in_another_function_does_not_flag_other_scans(
        self,
    ) -> None:
        """Pass when the covered scan is the only one under ``scripts/``."""
        self.write_config(gate_config(scanner_hook(r"^scripts/[^/]+\.py$")))
        self.write_script(
            "scripts/test_scanner.py", TWO_FUNCTION_SCANNING_SCRIPT_SOURCE
        )
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_module_glob_calls_are_detected(self) -> None:
        """Detect glob.glob, glob.iglob, and name-imported glob scans."""
        for label, source in MODULE_GLOB_SCRIPT_SOURCES.items():
            with self.subTest(form=label):
                self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
                self.write_script("scripts/test_scanner.py", source)
                self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("test-scanner", diagnostics[0])
                self.assertIn("scripts/helper.py", diagnostics[0])

    def test_module_glob_covered_by_files_regex_passes(self) -> None:
        """Accept a module glob scan that the files: regex fully covers."""
        self.write_config(gate_config(scanner_hook(r"^scripts/[^/]+\.py$")))
        self.write_script(
            "scripts/test_scanner.py", MODULE_GLOB_SCRIPT_SOURCES["glob.glob"]
        )
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_module_glob_outside_scripts_is_ignored(self) -> None:
        """Ignore a glob.glob scan of a directory outside ``scripts/``."""
        self.write_config(gate_config(scanner_hook(r"^docs/decisions/.*\.md$")))
        self.write_script("scripts/test_scanner.py", OUTSIDE_MODULE_GLOB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_glob_method_keyword_arguments_are_detected(self) -> None:
        """Detect Path.glob/rglob scans using pattern= and case_sensitive."""
        for label, source in GLOB_KEYWORD_ARGUMENT_SCRIPT_SOURCES.items():
            with self.subTest(form=label):
                self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
                self.write_script("scripts/test_scanner.py", source)
                self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

                diagnostics = self.run_checker().diagnostics

                self.assertEqual(1, len(diagnostics))
                self.assertIn("test-scanner", diagnostics[0])
                self.assertIn("scripts/helper.py", diagnostics[0])

    def test_glob_method_keyword_argument_covered_by_files_regex_passes(self) -> None:
        """Accept a pattern= scan that the files: regex fully covers."""
        self.write_config(gate_config(scanner_hook(r"^scripts/[^/]+\.py$")))
        self.write_script(
            "scripts/test_scanner.py",
            GLOB_KEYWORD_ARGUMENT_SCRIPT_SOURCES["pattern keyword"],
        )
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_glob_method_unsupported_keyword_is_ignored(self) -> None:
        """Ignore a Path.glob call whose keyword isn't a known static flag.

        ``recursive`` is not a ``Path.glob`` parameter, so a call using it
        is unrecognized syntax, not a scan the invariant can verify a
        pattern for; it is silently skipped rather than guessed at, the
        same as a computed pattern.
        """
        self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
        self.write_script(
            "scripts/test_scanner.py", UNSUPPORTED_GLOB_KEYWORD_SCRIPT_SOURCE
        )
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_glob_method_case_insensitive_detects_unmatched_files(self) -> None:
        """Detect a case-insensitive scan's match on a case-sensitive filesystem.

        ``Path(__file__).parent.glob("*.PY", case_sensitive=False)``
        reads ``helper.py`` on Linux at runtime even though ``*.PY``
        does not match ``helper.py`` case-sensitively. Discarding
        ``case_sensitive`` previously under-approximated this scan as
        matching nothing, reporting no diagnostic for a hook that only
        selects ``scripts/foo.py`` (issue #751).
        """
        self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
        self.write_script(
            "scripts/test_scanner.py",
            CASE_INSENSITIVE_MIXED_CASE_SCANNING_SCRIPT_SOURCE,
        )
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_glob_method_non_constant_case_sensitive_falls_back_to_case_sensitive(
        self,
    ) -> None:
        """Treat a Path.glob call with a non-constant case_sensitive as case-sensitive.

        A non-constant ``case_sensitive`` value cannot be evaluated
        statically. Discarding the whole scan previously left Rule 2's
        required-trigger set missing the files this scan selects, a
        false-positive source maintainer review on issue #792 flagged;
        the scan now falls back to evaluating the pattern
        case-sensitively instead, the same as an omitted keyword.
        Scanning an uppercase pattern (``*.PY``) flags an uppercase-named
        file without matching a lowercase-named file, verifying the fallback
        defaults to case-sensitive rather than case-insensitive resolution.
        """
        self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
        self.write_script(
            "scripts/test_scanner.py", NON_CONSTANT_CASE_SENSITIVE_SCRIPT_SOURCE
        )
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/matched.PY", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/matched.PY", diagnostics[0])
        self.assertNotIn("scripts/helper.py", diagnostics[0])

    def test_case_insensitive_glob_fallback_matches_pre_3_12(self) -> None:
        """The pre-3.12 fallback resolves the same files as native matching.

        ``Path.glob`` only accepts its own ``case_sensitive`` parameter
        on Python 3.12+; below that floor,
        ``checker._case_insensitive_glob`` evaluates the match
        directly so the result stays accurate (issue #751).
        """
        self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
        self.write_script(
            "scripts/test_scanner.py",
            CASE_INSENSITIVE_MIXED_CASE_SCANNING_SCRIPT_SOURCE,
        )
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        with unittest.mock.patch.object(checker.sys, "version_info", (3, 11, 0)):
            diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/helper.py", diagnostics[0])

    def test_case_insensitive_rglob_fallback_matches_nested_pre_3_12(self) -> None:
        """The pre-3.12 fallback resolves nested files in case-insensitive rglob.

        ``rglob`` scans expand to a recursive ``**`` pattern. On
        interpreters below Python 3.12, ``_case_insensitive_glob``
        exercises its recursive traversal and case-insensitive matching
        to detect files at depth > 0 (issue #751).
        """
        self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
        self.write_script(
            "scripts/test_scanner.py",
            CASE_INSENSITIVE_RGLOB_MIXED_CASE_SCANNING_SCRIPT_SOURCE,
        )
        self.write_script("scripts/nested/Helper.py", STDLIB_SCRIPT_SOURCE)

        with unittest.mock.patch.object(checker.sys, "version_info", (3, 11, 0)):
            diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/nested/Helper.py", diagnostics[0])

    def test_case_insensitive_glob_fallback_handles_symlink_cycle(self) -> None:
        """The pre-3.12 fallback terminates on symlink cycles during ** expansion.

        ``nested/loop`` points back to ``nested`` itself (a
        self-referencing loop). Because directory symlinks encountered
        during ``**`` expansion are not recursed into (mirroring
        ``Path.glob``'s default ``recurse_symlinks=False``, issue #792),
        traversal terminates without cycling or duplicating results.
        """
        nested = self.root / "scripts" / "nested"
        nested.mkdir(parents=True, exist_ok=True)
        helper = nested / "Helper.py"
        helper.write_text(STDLIB_SCRIPT_SOURCE, encoding="utf-8")
        try:
            (nested / "loop").symlink_to(nested)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks not supported on this platform")

        matches = checker._case_insensitive_glob(self.root / "scripts", "**/*.PY")

        self.assertEqual([helper], matches)

        self.write_config(gate_config(scanner_hook(r"^scripts/foo\.py$")))
        self.write_script(
            "scripts/test_scanner.py",
            CASE_INSENSITIVE_RGLOB_MIXED_CASE_SCANNING_SCRIPT_SOURCE,
        )

        with unittest.mock.patch.object(checker.sys, "version_info", (3, 11, 0)):
            diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/nested/Helper.py", diagnostics[0])
        self.assertNotIn("loop", diagnostics[0])

    def test_case_insensitive_glob_fallback_skips_symlinked_directories(
        self,
    ) -> None:
        """The pre-3.12 fallback does not recurse into a symlinked directory.

        ``Path.glob``'s default ``recurse_symlinks=False`` does not
        descend into a directory symlink during ``**`` expansion;
        ``_case_insensitive_glob`` previously diverged by following
        ``current.iterdir()`` into any directory, symlinked or not
        (issue #792). ``outside/sub/Deep.py`` sits one level below
        the symlink target so that reverting the skip yields
        ``link_dir/sub/Deep.py`` in the matches, unlike
        ``Path.glob``.
        """
        nested = self.root / "scripts" / "nested"
        nested.mkdir(parents=True, exist_ok=True)
        helper = nested / "Helper.py"
        helper.write_text(STDLIB_SCRIPT_SOURCE, encoding="utf-8")
        outside = self.root / "outside"
        (outside / "sub").mkdir(parents=True)
        (outside / "sub" / "Deep.py").write_text(STDLIB_SCRIPT_SOURCE, encoding="utf-8")
        try:
            (nested / "link_dir").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks not supported on this platform")

        matches = checker._case_insensitive_glob(self.root / "scripts", "**/*.PY")

        self.assertEqual([helper], matches)

    def test_case_insensitive_glob_fallback_traverses_literal_symlink_segment(
        self,
    ) -> None:
        """The pre-3.12 fallback traverses a literal symlink directory segment.

        ``Path.glob``'s default ``recurse_symlinks=False`` applies only
        to ``**`` recursion; a symlinked directory named literally in
        the pattern (such as ``link_dir/*.PY``) is traversed by
        ``Path.glob``, finding files inside the target directory
        (issue #792).
        """
        nested = self.root / "scripts" / "nested"
        nested.mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside"
        outside.mkdir()
        inside = outside / "Inside.py"
        inside.write_text(STDLIB_SCRIPT_SOURCE, encoding="utf-8")
        link_dir = nested / "link_dir"
        try:
            link_dir.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks not supported on this platform")

        matches = checker._case_insensitive_glob(nested, "link_dir/*.PY")

        self.assertEqual([link_dir / "Inside.py"], matches)

    def test_trigger_precision_rejects_unimported_unrelated_script(self) -> None:
        """Reject a files: trigger naming a script the entry never imports."""
        self.write_config(
            gate_config(widget_test_hook(r"^scripts/(test_widget|unrelated)\.py$"))
        )
        self.write_script("scripts/test_widget.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/unrelated.py", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("test-widget", diagnostics[0])
        self.assertIn("scripts/unrelated.py", diagnostics[0])

    def test_trigger_precision_accepts_directly_imported_script(self) -> None:
        """Accept a files: trigger naming a script the entry imports."""
        self.write_config(
            gate_config(widget_test_hook(r"^scripts/(test_widget|widget_helper)\.py$"))
        )
        self.write_script("scripts/test_widget.py", WIDGET_HELPER_IMPORT_SCRIPT_SOURCE)
        self.write_script("scripts/widget_helper.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_trigger_precision_accepts_script_exercised_through_copied_path(
        self,
    ) -> None:
        """Accept a script exercised through a copied path via COVERS.

        When a test script exercises another script without importing
        it directly -- for example by copying it into a test fixture
        checkout or running it through a subprocess or shell wrapper --
        a module-level ``COVERS`` tuple declares the relationship so
        Rule 2 accepts the trigger (issue #731).
        """
        self.write_config(
            gate_config(widget_test_hook(r"^scripts/(test_widget|exercised_tool)\.py$"))
        )
        self.write_script(
            "scripts/test_widget.py",
            (
                "from __future__ import annotations\n"
                'COVERS = ("scripts/exercised_tool.py",)\n'
            ),
        )
        self.write_script("scripts/exercised_tool.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_trigger_precision_accepts_declared_helper_consumer(self) -> None:
        """Accept a known consumer of a shared helper the entry imports.

        ``scripts/git_base.py`` is a ``HELPER_CONSUMERS`` key naming
        ``scripts/check_adr_amendments.py`` as a declared consumer
        (ADR-0005 Rule 2): a test hook for ``git_base.py`` may legitimately
        trigger on that consumer and its companion test, even though
        neither is imported by the test module itself.
        """
        hook = (
            "      - id: test-git-base\n"
            "        entry: python3 scripts/test_git_base.py\n"
            "        language: system\n"
            "        pass_filenames: false\n"
            "        files: '^scripts/(git_base|test_git_base|check_adr_amendments"
            "|test_check_adr_amendments)\\.py$'\n"
        )
        self.write_config(gate_config(hook, TEST_CHECK_ADR_AMENDMENTS_HOOK))
        self.write_script(
            "scripts/test_git_base.py",
            (
                "from __future__ import annotations\n"
                "if __package__:\n"
                "    from scripts import git_base\n"
                "else:\n"
                "    import git_base\n"
            ),
        )
        self.write_script("scripts/git_base.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/check_adr_amendments.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/test_check_adr_amendments.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_trigger_precision_still_rejects_script_outside_the_cluster(self) -> None:
        """Reject an unrelated script even when a declared cluster also matches."""
        hook = (
            "      - id: test-git-base\n"
            "        entry: python3 scripts/test_git_base.py\n"
            "        language: system\n"
            "        pass_filenames: false\n"
            "        files: '^scripts/(git_base|test_git_base|check_adr_amendments"
            "|test_check_adr_amendments|unrelated)\\.py$'\n"
        )
        self.write_config(gate_config(hook, TEST_CHECK_ADR_AMENDMENTS_HOOK))
        self.write_script(
            "scripts/test_git_base.py",
            (
                "from __future__ import annotations\n"
                "if __package__:\n"
                "    from scripts import git_base\n"
                "else:\n"
                "    import git_base\n"
            ),
        )
        self.write_script("scripts/git_base.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/check_adr_amendments.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/test_check_adr_amendments.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/unrelated.py", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("test-git-base", diagnostics[0])
        self.assertIn("scripts/unrelated.py", diagnostics[0])

    def test_trigger_precision_ignores_scan_required_scripts(self) -> None:
        """Accept a broad trigger a directory scan already requires (Rule 1)."""
        self.write_config(gate_config(scanner_hook(r"^scripts/[^/]+\.py$")))
        self.write_script("scripts/test_scanner.py", SCANNING_SCRIPT_SOURCE)
        self.write_script("scripts/unimported_helper.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_trigger_precision_accepts_case_insensitive_scan_match(self) -> None:
        """Propagate a scan's case_sensitive value into Rule 2's required set.

        ADR-0005 Rule 2 (issue #731) accepts a files: trigger naming
        every script a directory scan requires (Rule 1,
        ``_scripts_scan_patterns``). A case-insensitive scan
        (``Path.glob("*.PY", case_sensitive=False)``) matches
        ``scripts/helper.py`` even though the pattern's extension is
        uppercase; if ``_required_trigger_scripts`` dropped
        ``case_sensitive`` when calling ``_glob_scan_files``, the scan
        would be re-evaluated case-sensitively, leave
        ``scripts/helper.py`` out of the required set, and falsely
        flag the files: trigger naming it as unrelated (issue #792).
        """
        self.write_config(
            gate_config(widget_test_hook(r"^scripts/(test_widget|helper)\.py$"))
        )
        self.write_script(
            "scripts/test_widget.py",
            CASE_INSENSITIVE_MIXED_CASE_SCANNING_SCRIPT_SOURCE,
        )
        self.write_script("scripts/helper.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_trigger_precision_skips_hooks_without_hook_level_files(self) -> None:
        """Exempt a hook with no hook-level files: key from Rule 2.

        A missing ``files:`` key matches every path (ADR-0005 Rule 1),
        but it names no specific script, so Rule 2 has nothing to judge.
        """
        self.write_config(gate_config(widget_test_hook()))
        self.write_script("scripts/test_widget.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/unrelated.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_trigger_precision_skips_always_run_hooks(self) -> None:
        """Exempt an always_run: true hook from Rule 2."""
        self.write_config(
            gate_config(
                widget_test_hook(
                    r"^scripts/(test_widget|unrelated)\.py$",
                    "        always_run: true\n",
                )
            )
        )
        self.write_script("scripts/test_widget.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/unrelated.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_trigger_precision_ignores_non_test_entry_scripts(self) -> None:
        """Exempt a hook whose entry is not a ``test_*.py`` module from Rule 2."""
        hook = (
            "      - id: widget-tool\n"
            "        entry: python3 scripts/widget_tool.py\n"
            "        language: system\n"
            "        pass_filenames: false\n"
            "        files: '^scripts/(widget_tool|unrelated)\\.py$'\n"
        )
        self.write_config(gate_config(hook))
        self.write_script("scripts/widget_tool.py", STDLIB_SCRIPT_SOURCE)
        self.write_script("scripts/unrelated.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_missing_config_file_fails(self) -> None:
        """Reject a gate configuration file that does not exist."""
        report = self.run_checker()

        self.assertEqual(1, len(report.diagnostics))
        self.assertTrue(report.diagnostics[0].startswith("ERROR: "))
        self.assertIn(".pre-commit-config.yaml", report.diagnostics[0])

    def test_empty_repos_list_fails(self) -> None:
        """Reject a gate configuration that defines no hooks."""
        self.write_config("repos: []\n")

        report = self.run_checker()

        self.assertEqual(1, len(report.diagnostics))
        self.assertIn("at least one hook", report.diagnostics[0])
        self.assertEqual(0, report.hooks_checked)


class TestScriptRegistrationTests(unittest.TestCase):
    """Verify every top-level scripts/test_*.py file runs from a hook (issue #958)."""

    def setUp(self) -> None:
        """Create an isolated repository root for each test."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.config_path = self.root / ".pre-commit-config.yaml"

    def write_config(self, yaml_text: str) -> Path:
        """Write the temporary gate configuration and return its path."""
        self.config_path.write_text(yaml_text, encoding="utf-8")
        return self.config_path

    def write_file(self, relative_posix: str, source: str) -> None:
        """Write one file under the temporary repository root."""
        path = self.root / relative_posix
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def write_ci_test_hook(
        self,
        script: str,
        top_level: str = "",
        hook_lines: str = "",
        hook_id: str = "test-stages",
    ) -> None:
        """Write a CI configuration whose one ``repo: local`` hook runs *script*.

        *top_level* goes before ``repos:`` (such as a ``default_stages``
        line) and *hook_lines* is appended to the hook mapping (such as
        a ``stages`` line). *hook_id* names the hook; override it when a
        test asserts on hook identity or when a descriptive id aids
        failure output.
        """
        repos = (
            "repos:\n"
            "  - repo: local\n"
            "    hooks:\n"
            f"      - id: {hook_id}\n"
            f"        entry: python3 {script}\n"
            "        language: system\n"
            "        pass_filenames: false\n"
        )
        self.write_file(".github/pre-commit-ci.yaml", top_level + repos + hook_lines)

    def run_checker(self) -> checker.GateReport:
        """Check the temporary gate configuration."""
        return checker.check_config(self.config_path, repo_root=self.root)

    def test_unregistered_test_script_fails(self) -> None:
        """Flag a top-level scripts/test_*.py file with no hook anywhere."""
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/test_orphan.py", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/test_orphan.py", diagnostics[0])
        self.assertIn("has no gate hook", diagnostics[0])

    def test_script_registered_in_the_same_config_passes(self) -> None:
        """Accept a test script whose own hook runs it."""
        self.write_config(gate_config(scanner_hook()))
        self.write_file("scripts/test_scanner.py", SCANNING_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_script_registered_only_in_the_ci_configuration_passes(self) -> None:
        """Accept a test script hooked only in .github/pre-commit-ci.yaml.

        ADR-0005 splits the hook set across both files; a suite hooked
        only in the CI configuration must not be flagged just because
        the gate configuration is the one under check.
        """
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/test_ci_only.py", STDLIB_SCRIPT_SOURCE)
        self.write_ci_test_hook("scripts/test_ci_only.py", hook_id="test-ci-only")

        self.assertEqual([], self.run_checker().diagnostics)

    def test_entry_with_interpreter_flag_registers_the_script(self) -> None:
        """Accept a ``language: python`` entry with a flag before the script.

        ``python -B scripts/test_flagged.py`` is a real repository
        pattern (``test-harness-integrity``, ``test-skill-frontmatter``);
        the stricter ``language: system`` "plain arguments only" rule
        does not apply to ``language: python`` hooks.
        """
        self.write_config(
            gate_config(python_hook(PINNED_DEPENDENCIES_LINE)).replace(
                "entry: check-json", "entry: python -B scripts/test_flagged.py"
            )
        )
        self.write_file("scripts/test_flagged.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_allowlisted_script_is_exempt(self) -> None:
        """Accept an unregistered script named in ALLOWED_UNREGISTERED_TEST_SCRIPTS."""
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/test_orphan.py", STDLIB_SCRIPT_SOURCE)

        with unittest.mock.patch.object(
            checker,
            "ALLOWED_UNREGISTERED_TEST_SCRIPTS",
            frozenset({"scripts/test_orphan.py"}),
        ):
            diagnostics = self.run_checker().diagnostics

        self.assertEqual([], diagnostics)

    def test_nested_test_script_is_not_scanned(self) -> None:
        """Ignore a test_*.py file nested below the top-level scripts/ directory."""
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/tools/test_nested.py", STDLIB_SCRIPT_SOURCE)

        self.assertEqual([], self.run_checker().diagnostics)

    def test_script_registered_with_non_gate_stage_fails(self) -> None:
        """Reject a sibling hook that registers a script outside the gate stage.

        A hook with ``stages: [manual]`` never runs during the gate's
        ``pre-commit`` stage, so it must not satisfy registration even
        though its ``entry:`` names the script (issue #1019).
        """
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/test_manual.py", STDLIB_SCRIPT_SOURCE)
        self.write_ci_test_hook(
            "scripts/test_manual.py",
            hook_lines=STAGES_MANUAL_LINE,
            hook_id="test-manual",
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/test_manual.py", diagnostics[0])
        self.assertIn("has no gate hook", diagnostics[0])

    def test_script_registered_under_inherited_non_gate_default_stages_fails(
        self,
    ) -> None:
        """Reject a hook that inherits a ``default_stages`` without the gate stage.

        A hook with no ``stages`` of its own inherits the configuration's
        ``default_stages``; when that list omits ``pre-commit``, the hook
        never runs during the gate stage either (issue #1019).
        """
        config_text = (
            "default_stages: [manual]\n"
            + gate_config(python_hook(PINNED_DEPENDENCIES_LINE))
        ).replace("entry: check-json", "entry: python3 scripts/test_orphan.py")
        self.write_config(config_text)
        self.write_file("scripts/test_orphan.py", STDLIB_SCRIPT_SOURCE)

        diagnostics = self.run_checker().diagnostics

        # A config-wide default_stages without the gate stage also trips
        # _check_default_stages; this test's concern is the separate
        # registration diagnostic for the script itself.
        self.assertEqual(2, len(diagnostics))
        registration_diagnostics = [d for d in diagnostics if "has no gate hook" in d]
        self.assertEqual(1, len(registration_diagnostics))
        self.assertIn("scripts/test_orphan.py", registration_diagnostics[0])

    def test_script_registered_with_empty_stages_inheriting_gate_default_stages_passes(
        self,
    ) -> None:
        """Accept a hook with ``stages: []`` under ``default_stages: [pre-commit]``.

        pre-commit treats an empty ``stages`` list like a missing one and
        falls back to ``default_stages`` (``if not ret['stages']`` in
        ``pre_commit/repository.py``), so the hook runs during the gate
        stage and registers its script (issue #1063).
        """
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/test_empty_stages.py", STDLIB_SCRIPT_SOURCE)
        self.write_ci_test_hook(
            "scripts/test_empty_stages.py",
            top_level="default_stages: [pre-commit]\n",
            hook_lines=STAGES_EMPTY_LINE,
        )

        self.assertEqual([], self.run_checker().diagnostics)

    def test_script_registered_with_empty_stages_and_no_default_stages_passes(
        self,
    ) -> None:
        """Accept a hook with ``stages: []`` and no ``default_stages``.

        With neither list set, pre-commit runs the hook in every stage,
        the gate stage included (issue #1063).
        """
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/test_empty_stages.py", STDLIB_SCRIPT_SOURCE)
        self.write_ci_test_hook(
            "scripts/test_empty_stages.py",
            hook_lines=STAGES_EMPTY_LINE,
        )

        self.assertEqual([], self.run_checker().diagnostics)

    def test_script_registered_with_empty_stages_inheriting_non_gate_default_stages_fails(
        self,
    ) -> None:
        """Reject a hook with ``stages: []`` under ``default_stages: [manual]``.

        The empty list falls back to ``default_stages``, which omits the
        gate stage, so the hook never runs in a gate rehearsal
        (issue #1063).
        """
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/test_empty_stages.py", STDLIB_SCRIPT_SOURCE)
        self.write_ci_test_hook(
            "scripts/test_empty_stages.py",
            top_level="default_stages: [manual]\n",
            hook_lines=STAGES_EMPTY_LINE,
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/test_empty_stages.py", diagnostics[0])
        self.assertIn("has no gate hook", diagnostics[0])

    def test_script_registered_under_empty_default_stages_fails(self) -> None:
        """Reject a hook that inherits an empty ``default_stages`` list.

        Unlike an empty hook ``stages`` list, an empty ``default_stages``
        list has no further fallback: pre-commit fills in every stage only
        when the key is missing, so the hook runs in no stage
        (issue #1063).
        """
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/test_empty_defaults.py", STDLIB_SCRIPT_SOURCE)
        self.write_ci_test_hook(
            "scripts/test_empty_defaults.py",
            top_level="default_stages: []\n",
            hook_id="test-empty-defaults",
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/test_empty_defaults.py", diagnostics[0])
        self.assertIn("has no gate hook", diagnostics[0])

    def test_script_referenced_under_third_party_repo_fails(self) -> None:
        """Reject a third-party (non-``local``) repo entry's registration.

        A non-``local`` entry's hooks run from a VCS clone outside this
        repository, so an ``entry:`` string matching a ``scripts/test_*.py``
        path there does not execute this repository's test suite
        (issue #1019).
        """
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file("scripts/test_remote.py", STDLIB_SCRIPT_SOURCE)
        self.write_file(
            ".github/pre-commit-ci.yaml",
            (
                "repos:\n"
                "  - repo: https://github.com/example/repo\n"
                "    rev: v1.0.0\n"
                "    hooks:\n"
                "      - id: remote-hook\n"
                "        entry: python3 scripts/test_remote.py\n"
            ),
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/test_remote.py", diagnostics[0])
        self.assertIn("has no gate hook", diagnostics[0])

    def test_malformed_sibling_configuration_emits_diagnostic(self) -> None:
        """Surface a sibling configuration's load failure as a diagnostic.

        A sibling file that exists but fails to parse must not be
        silently skipped: that would mask its registrations and leave
        only a confusing "has no gate hook" diagnostic for the scripts
        it actually registers (issue #1019).
        """
        self.write_config(gate_config(python_hook(PINNED_DEPENDENCIES_LINE)))
        self.write_file(".github/pre-commit-ci.yaml", "invalid: [yaml: unclosed")

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn(".github/pre-commit-ci.yaml", diagnostics[0])
        self.assertIn("gate configuration is not valid YAML", diagnostics[0])

    def test_test_class_defined_after_unittest_main_fails(self) -> None:
        """Flag a scripts/test_*.py module defining a class after unittest.main().

        PR #1025 appended new TestCase subclasses after the
        ``unittest.main()`` guard across four files; each class ran
        zero tests and the gate reported a clean pass anyway
        (issue #1053).
        """
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "class ValidTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n\n"
                "class OmittedTests(unittest.TestCase):\n"
                "    def test_two(self) -> None:\n"
                "        pass\n"
            ),
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/test_scanner.py", diagnostics[0])
        self.assertIn("OmittedTests", diagnostics[0])
        self.assertIn("after unittest.main()", diagnostics[0])

    def test_test_script_with_main_at_eof_passes(self) -> None:
        """Accept a test script where unittest.main() is at the end of the file."""
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "class CleanTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n"
            ),
        )

        self.assertEqual([], self.run_checker().diagnostics)

    def test_function_defined_after_unittest_main_fails(self) -> None:
        """Flag a helper function defined after the ``__main__`` guard.

        A trailing ``ast.FunctionDef`` is unreachable the same way a
        trailing ``ast.ClassDef`` is: ``unittest.main()`` calls
        ``sys.exit()`` before the interpreter ever binds it.
        """
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "class ValidTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n\n"
                "def helper() -> None:\n"
                "    pass\n"
            ),
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/test_scanner.py", diagnostics[0])
        self.assertIn("function helper", diagnostics[0])
        self.assertIn("after unittest.main()", diagnostics[0])

    def test_test_script_without_main_guard_is_exempt(self) -> None:
        """Accept a test script with no top-level ``__main__`` guard at all.

        This rule only polices what follows an existing guard; a script
        with none is not this rule's concern.
        """
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "class ValidTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n"
            ),
        )

        self.assertEqual([], self.run_checker().diagnostics)

    def test_reversed_main_guard_flags_trailing_definition(self) -> None:
        """Flag a definition following a guard with reversed operand order."""
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "class ValidTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n\n"
                "if '__main__' == __name__:\n"
                "    unittest.main()\n\n"
                "class OmittedTests(unittest.TestCase):\n"
                "    def test_two(self) -> None:\n"
                "        pass\n"
            ),
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/test_scanner.py", diagnostics[0])
        self.assertIn("OmittedTests", diagnostics[0])
        self.assertIn("after unittest.main()", diagnostics[0])

    def test_async_function_defined_after_unittest_main_fails(self) -> None:
        """Flag an async helper function defined after the ``__main__`` guard."""
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "class ValidTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n\n"
                "async def async_helper() -> None:\n"
                "    pass\n"
            ),
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(1, len(diagnostics))
        self.assertIn("scripts/test_scanner.py", diagnostics[0])
        self.assertIn("function async_helper", diagnostics[0])
        self.assertIn("after unittest.main()", diagnostics[0])

    def test_multiple_definitions_after_unittest_main_produce_multiple_diagnostics(
        self,
    ) -> None:
        """Emit one diagnostic for each definition following unittest.main()."""
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "class ValidTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n\n"
                "class FirstOmitted(unittest.TestCase):\n"
                "    def test_first(self) -> None:\n"
                "        pass\n\n"
                "def second_omitted() -> None:\n"
                "    pass\n"
            ),
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(2, len(diagnostics))
        self.assertIn("class FirstOmitted", diagnostics[0])
        self.assertIn("function second_omitted", diagnostics[1])

    def test_nested_definitions_inside_compound_statements_after_main_fail(
        self,
    ) -> None:
        """Flag trailing definitions nested within compound statements."""
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "class ValidTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n\n"
                "if True:\n"
                "    class NestedInIf(unittest.TestCase):\n"
                "        def test_nested(self) -> None:\n"
                "            pass\n\n"
                "try:\n"
                "    def nested_in_try() -> None:\n"
                "        pass\n"
                "except Exception:\n"
                "    pass\n"
            ),
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(2, len(diagnostics))
        self.assertIn("class NestedInIf", diagnostics[0])
        self.assertIn("function nested_in_try", diagnostics[1])

    def test_nested_definitions_inside_try_star_after_main_fail(self) -> None:
        """Flag trailing definitions nested within ast.TryStar compound statements.

        ``ast.TryStar`` (the ``try``/``except*`` syntax from PEP 654) is a
        direct subclass of ``ast.stmt``, not ``ast.Try``, so it needs its
        own branch in ``_compound_child_blocks`` (issue #1131).
        Verifies trailing definitions inside ``try``, ``except*``, ``else``,
        and ``finally`` blocks.
        """
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "class ValidTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n\n"
                "try:\n"
                "    class BodyOmitted(unittest.TestCase):\n"
                "        def test_body(self) -> None:\n"
                "            pass\n"
                "except* Exception:\n"
                "    def handler_omitted() -> None:\n"
                "        pass\n"
                "else:\n"
                "    class ElseOmitted(unittest.TestCase):\n"
                "        def test_else(self) -> None:\n"
                "            pass\n"
                "finally:\n"
                "    def finally_omitted() -> None:\n"
                "        pass\n"
            ),
        )

        diagnostics = self.run_checker().diagnostics

        self.assertEqual(4, len(diagnostics))
        self.assertIn("class BodyOmitted", diagnostics[0])
        self.assertIn("class ElseOmitted", diagnostics[1])
        self.assertIn("function finally_omitted", diagnostics[2])
        self.assertIn("function handler_omitted", diagnostics[3])

    def test_early_main_guard_without_unittest_main_does_not_flag_intervening_definitions(
        self,
    ) -> None:
        """Scan past an early __main__ guard lacking unittest.main() to find the real guard."""
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import unittest\n\n"
                "if __name__ == '__main__':\n"
                "    print('pre-test setup')\n\n"
                "class ValidTests(unittest.TestCase):\n"
                "    def test_one(self) -> None:\n"
                "        pass\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n"
            ),
        )

        self.assertEqual([], self.run_checker().diagnostics)

    def test_main_guard_without_unittest_main_call_is_exempt(self) -> None:
        """Accept a test script whose __main__ guard does not invoke unittest.main()."""
        self.write_config(gate_config(scanner_hook()))
        self.write_file(
            "scripts/test_scanner.py",
            (
                "import sys\n\n"
                "if __name__ == '__main__':\n"
                "    sys.exit(0)\n\n"
                "class SomeHelper:\n"
                "    pass\n"
            ),
        )

        self.assertEqual([], self.run_checker().diagnostics)


class GateInvariantMutationTests(unittest.TestCase):
    """Verify unit tests fail when hardened gate-invariant protections are mutated.

    PR #820 (issue #792) hardened ``_case_insensitive_glob``,
    ``_glob_method_pattern_argument``, and ``_required_trigger_scripts``
    against case-sensitivity and symlink-traversal defects. During that
    PR's review, five of those protections were each reverted by hand to
    confirm the existing unit tests would actually catch the regression;
    all five mutation probes had to be run manually and the outcomes
    recorded in the PR description (issue #844). These tests automate
    that mutation probe: each patches ``check_gate_invariant`` with a
    reverted implementation and asserts the named existing
    ``CheckConfigTests`` method(s) fail under it, so a future change that
    silently defeats one of these protections is caught here instead of
    requiring another manual review pass.
    """

    def assert_test_fails_under_mutation(
        self,
        test_method_names: str | tuple[str, ...],
        target_attr: str,
        mutated_impl: Any,
    ) -> None:
        """Assert each named ``CheckConfigTests`` method fails under *mutated_impl*.

        *target_attr* is replaced on the ``check_gate_invariant`` module
        for the duration of each run, which also redirects any
        unqualified call to it from elsewhere in the module -- the same
        way ``CheckConfigTests.run_checker`` reaches it.
        """
        names = (
            (test_method_names,)
            if isinstance(test_method_names, str)
            else test_method_names
        )
        for name in names:
            with self.subTest(test=name):
                test_case = CheckConfigTests(name)
                with unittest.mock.patch.object(checker, target_attr, mutated_impl):
                    result = unittest.TestResult()
                    test_case.run(result)
                    if result.skipped:
                        self.skipTest(f"{name} skipped: {result.skipped[0][1]}")
                    if result.errors:
                        self.fail(
                            f"{name} encountered an unexpected runtime error when "
                            f"{target_attr} was mutated: {result.errors[0][1]}"
                        )
                    self.assertTrue(
                        len(result.failures) > 0,
                        f"{name} unexpectedly passed when {target_attr} was mutated",
                    )

    def test_case_insensitive_glob_symlink_skip_mutation_fails(self) -> None:
        """Reverting the ``**`` symlink skip must fail the symlink-skip tests.

        Finding F1 (issue #844): reverting
        ``entry.is_dir() and not entry.is_symlink()`` to ``entry.is_dir()``
        during ``**`` expansion let traversal recurse into symlinked
        directories again, including a self-referencing symlink cycle.
        """

        def mutated_glob(base: Path, pattern: str) -> list[Path]:
            candidates = [base]
            for segment in pattern.split("/"):
                if segment == "**":
                    expanded: list[Path] = []
                    stack = list(candidates)
                    while stack:
                        current = stack.pop()
                        expanded.append(current)
                        if current.is_dir():
                            try:
                                for entry in current.iterdir():
                                    if entry.is_dir():  # mutation: symlink skip dropped
                                        stack.append(entry)
                            except OSError:
                                continue
                    candidates = expanded
                    continue
                regex = re.compile(fnmatch.translate(segment), re.IGNORECASE)
                next_candidates: list[Path] = []
                for candidate in candidates:
                    if not candidate.is_dir():
                        continue
                    try:
                        entries = list(candidate.iterdir())
                    except OSError:
                        continue
                    next_candidates.extend(
                        entry for entry in entries if regex.match(entry.name)
                    )
                candidates = next_candidates
            return candidates

        self.assert_test_fails_under_mutation(
            (
                "test_case_insensitive_glob_fallback_skips_symlinked_directories",
                "test_case_insensitive_glob_fallback_handles_symlink_cycle",
            ),
            "_case_insensitive_glob",
            mutated_glob,
        )

    def test_case_insensitive_glob_literal_symlink_skip_mutation_fails(self) -> None:
        """Skipping literal symlink candidates must fail the literal-segment test.

        Finding (issue #844, item 2): ``Path.glob``'s
        ``recurse_symlinks=False`` default applies only to ``**``
        expansion, not a symlinked directory named literally in the
        pattern. Adding a symlink skip to literal-segment matching too
        stops traversal from ever descending into ``link_dir`` for a
        pattern like ``link_dir/*.PY``.
        """

        def mutated_glob(base: Path, pattern: str) -> list[Path]:
            candidates = [base]
            for segment in pattern.split("/"):
                if segment == "**":
                    expanded: list[Path] = []
                    stack = list(candidates)
                    while stack:
                        current = stack.pop()
                        expanded.append(current)
                        if current.is_dir():
                            try:
                                for entry in current.iterdir():
                                    if entry.is_dir() and not entry.is_symlink():
                                        stack.append(entry)
                            except OSError:
                                continue
                    candidates = expanded
                    continue
                regex = re.compile(fnmatch.translate(segment), re.IGNORECASE)
                next_candidates: list[Path] = []
                for candidate in candidates:
                    if not candidate.is_dir():
                        continue
                    try:
                        entries = list(candidate.iterdir())
                    except OSError:
                        continue
                    next_candidates.extend(
                        entry
                        for entry in entries
                        if regex.match(entry.name)
                        # mutation: literal segments now also skip symlinks
                        and not entry.is_symlink()
                    )
                candidates = next_candidates
            return candidates

        self.assert_test_fails_under_mutation(
            "test_case_insensitive_glob_fallback_traverses_literal_symlink_segment",
            "_case_insensitive_glob",
            mutated_glob,
        )

    def test_trigger_precision_case_sensitive_drop_mutation_fails(self) -> None:
        """Dropping case_sensitive from Rule 2's required set must fail the scan-match test.

        Finding (issue #844, item 3): if ``_required_trigger_scripts``
        passed a constant ``True`` instead of propagating a scan's own
        ``case_sensitive`` value to ``_glob_scan_files``, a
        case-insensitive scan's matches would be re-evaluated
        case-sensitively and dropped from Rule 2's required set.
        """

        def mutated_required_trigger_scripts(
            script: str,
            tree: ast.Module,
            repo_root: Path,
        ) -> set[str]:
            dependencies = checker._scan_entry_imports(script, tree, repo_root).visited
            required = set(dependencies)
            for helper, consumers in checker.HELPER_CONSUMERS.items():
                cluster = {helper, *consumers}
                if dependencies & cluster:
                    required |= cluster
            for (
                directory,
                glob_pattern,
                _case_sensitive,
            ) in checker._scripts_scan_patterns(tree, script):
                # mutation: case_sensitive dropped in favor of a constant
                required |= checker._glob_scan_files(
                    repo_root, directory, glob_pattern, True
                )
            required |= checker._module_covers(tree)
            for member in list(required):
                if not checker._is_test_script(member):
                    required.add(checker._companion_test_script(member))
            return required

        self.assert_test_fails_under_mutation(
            "test_trigger_precision_accepts_case_insensitive_scan_match",
            "_required_trigger_scripts",
            mutated_required_trigger_scripts,
        )

    def test_glob_method_non_constant_discard_mutation_fails(self) -> None:
        """Discarding a non-constant case_sensitive scan must fail the fallback test.

        Finding (issue #844, item 4): returning ``None`` for a
        non-constant ``case_sensitive`` keyword discards the whole scan
        instead of falling back to case-sensitive matching, which drops
        the uppercase-named file match the fallback test asserts on.
        """

        def mutated_pattern_argument(
            node: ast.Call,
        ) -> tuple[ast.expr, bool] | None:
            if len(node.args) > 1:
                return None
            pattern_keywords = [
                keyword.value for keyword in node.keywords if keyword.arg == "pattern"
            ]
            if node.args:
                if pattern_keywords:
                    return None
                pattern_node = node.args[0]
            else:
                if len(pattern_keywords) != 1:
                    return None
                pattern_node = pattern_keywords[0]
            case_sensitive = True
            for keyword in node.keywords:
                if keyword.arg == "pattern":
                    continue
                if keyword.arg not in checker.GLOB_METHOD_SUPPORTED_KEYWORDS:
                    return None
                if not (
                    isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, bool)
                ):
                    # mutation: restored discard of the whole scan
                    return None
                case_sensitive = keyword.value.value
            return pattern_node, case_sensitive

        self.assert_test_fails_under_mutation(
            "test_glob_method_non_constant_case_sensitive_falls_back_to_case_sensitive",
            "_glob_method_pattern_argument",
            mutated_pattern_argument,
        )

    def test_glob_method_fallback_sensitivity_flip_mutation_fails(self) -> None:
        """Flipping the fallback default to case-insensitive must fail the fallback test.

        Finding (issue #844, item 5): initializing ``case_sensitive``
        to ``False`` instead of ``True`` makes an omitted or
        non-constant keyword under-approximate as a case-insensitive
        scan -- the opposite of ``Path.glob``'s own default.
        """

        def mutated_pattern_argument(
            node: ast.Call,
        ) -> tuple[ast.expr, bool] | None:
            if len(node.args) > 1:
                return None
            pattern_keywords = [
                keyword.value for keyword in node.keywords if keyword.arg == "pattern"
            ]
            if node.args:
                if pattern_keywords:
                    return None
                pattern_node = node.args[0]
            else:
                if len(pattern_keywords) != 1:
                    return None
                pattern_node = pattern_keywords[0]
            case_sensitive = False  # mutation: fallback flipped to case-insensitive
            for keyword in node.keywords:
                if keyword.arg == "pattern":
                    continue
                if keyword.arg not in checker.GLOB_METHOD_SUPPORTED_KEYWORDS:
                    return None
                if not (
                    isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, bool)
                ):
                    continue
                case_sensitive = keyword.value.value
            return pattern_node, case_sensitive

        self.assert_test_fails_under_mutation(
            "test_glob_method_non_constant_case_sensitive_falls_back_to_case_sensitive",
            "_glob_method_pattern_argument",
            mutated_pattern_argument,
        )

    def test_assert_test_fails_under_mutation_surfaces_runtime_error(self) -> None:
        """Exceptions raised by mutated_impl must fail with unexpected runtime error."""
        case = GateInvariantMutationTests()

        def raising_impl(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("simulated mutation runtime failure")

        with self.assertRaises(AssertionError) as cm:
            case.assert_test_fails_under_mutation(
                "test_glob_method_non_constant_case_sensitive_falls_back_to_case_sensitive",
                "_glob_method_pattern_argument",
                raising_impl,
            )

        self.assertIn(
            "encountered an unexpected runtime error when "
            "_glob_method_pattern_argument was mutated",
            str(cm.exception),
        )
        self.assertIn("simulated mutation runtime failure", str(cm.exception))

    def test_assert_test_fails_under_mutation_propagates_skip(self) -> None:
        """Target tests that skip must propagate the skip via self.skipTest."""
        case = GateInvariantMutationTests()

        def skipping_impl(*_args: Any, **_kwargs: Any) -> Any:
            raise unittest.SkipTest("simulated skip condition")

        with self.assertRaises(unittest.SkipTest) as cm:
            case.assert_test_fails_under_mutation(
                "test_glob_method_non_constant_case_sensitive_falls_back_to_case_sensitive",
                "_glob_method_pattern_argument",
                skipping_impl,
            )

        self.assertIn("simulated skip condition", str(cm.exception))


# ADR-0005 Rule 2 documents a ``HELPER_CONSUMERS`` (helper, consumer)
# relationship by stating it, within a single amendment section, in
# one of four recurring grammatical shapes (a cluster list's
# ``(consumers: ...)`` parenthetical, a "declares X as a Y consumer"
# sentence, a "HELPER_CONSUMERS gains X as a declared consumer of Y"
# sentence, or a "X as a declared consumer of both Y and Z" sentence).
# Parsing is scoped to one ``## Amendment (...)`` section at a time so
# a pair is only recognized when the ADR text actually asserts the
# relationship, rather than merely mentioning both names somewhere
# nearby in a longer document (issue #916) or in an unrelated section
# that happens to also mention ``HELPER_CONSUMERS`` (issue #930). A
# "HELPER_CONSUMERS gains ... as a declared consumer of all N shared
# helpers" collective reference is resolved against the shared-helper
# names that sentence already introduced by possessive mention (for
# example "`scripts/x.py`'s `some_function`"), so a future amendment
# using that natural collective phrasing does not need a new,
# issue-specific pattern (issue #930).
_ADR_SCRIPT_NAME = r"(?:scripts/)?[\w./-]+\.py"
_ADR_WS = r"\s+"
_ADR_AMENDMENT_HEADING = re.compile(r"^## Amendment\s*\([^)]*\)\s*$", re.MULTILINE)
_ADR_SECTION_HEADING = re.compile(r"^##\s+", re.MULTILINE)
_ADR_CLUSTER_LIST = re.compile(
    rf"`({_ADR_SCRIPT_NAME})`\s*\(consumers?:\s*([^)]*)\)", re.DOTALL
)
_ADR_DECLARES_IN = re.compile(
    rf"declares{_ADR_WS}`({_ADR_SCRIPT_NAME})`{_ADR_WS}as{_ADR_WS}an?{_ADR_WS}"
    rf"`({_ADR_SCRIPT_NAME})`{_ADR_WS}consumer{_ADR_WS}in{_ADR_WS}`HELPER_CONSUMERS`",
    re.DOTALL,
)
_ADR_GAINS_CLAUSE = re.compile(
    rf"`HELPER_CONSUMERS`{_ADR_WS}gains{_ADR_WS}"
    rf"(?P<consumers>(?:(?!{_ADR_WS}as{_ADR_WS}).)+?)"
    rf"{_ADR_WS}as{_ADR_WS}(?:a{_ADR_WS})?declared{_ADR_WS}consumers?{_ADR_WS}of{_ADR_WS}"
    rf"(?P<helpers>(?:both{_ADR_WS})?`{_ADR_SCRIPT_NAME}`"
    rf"(?:(?:\s*,\s*(?:and{_ADR_WS})?|{_ADR_WS}and{_ADR_WS})"
    rf"(?!`{_ADR_SCRIPT_NAME}`{_ADR_WS}as{_ADR_WS})`{_ADR_SCRIPT_NAME}`)*"
    rf"|all{_ADR_WS}(?P<collective_count>\w+){_ADR_WS}shared{_ADR_WS}helpers?)",
    re.DOTALL,
)
_ADR_BOTH_HELPERS = re.compile(
    rf"`({_ADR_SCRIPT_NAME})`{_ADR_WS}as{_ADR_WS}a{_ADR_WS}declared{_ADR_WS}consumer"
    rf"{_ADR_WS}of{_ADR_WS}both{_ADR_WS}`({_ADR_SCRIPT_NAME})`\s*\([^)]*\)\s*and"
    rf"{_ADR_WS}`({_ADR_SCRIPT_NAME})`",
    re.DOTALL,
)
_ADR_POSSESSIVE_NAME = re.compile(rf"`({_ADR_SCRIPT_NAME})`'s")
_WORD_TO_NUM: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
}
# A sentence-ending period outside inline code spans, so scanning
# backward for "the start of this sentence" ignores periods inside
# backtick-quoted text while recognizing periods ending sentences that
# conclude with unquoted or quoted script names. Code spans are bounded
# to the same line and cannot contain sentence-ending periods, so an
# unterminated backtick in an earlier sentence cannot swallow real
# sentence boundaries across lines or paragraphs.
_ADR_SENTENCE_END = re.compile(
    r"(`+)(?:(?!\.(?:\s|\Z))[^\n])*?\1|(?P<period>\.(?:\s|\Z))"
)


def _adr_0005_normalize_name(name: str) -> str:
    """Normalize a backtick-quoted script name to a repository-relative path.

    A bare basename (no directory component, the form the #731
    amendment's cluster list uses for consumers) is normalized to a
    ``scripts/``-relative path so it compares equal to
    ``HELPER_CONSUMERS``'s own keys and values. A name that already
    names a directory (for example a ``tests/`` fixture) is left
    unchanged rather than incorrectly nested under ``scripts/``.
    Path components are normalized to handle redundant relative
    or leading slashes.
    """
    cleaned = posixpath.normpath(name).lstrip("/")
    if posixpath.dirname(cleaned):
        return cleaned
    return f"scripts/{cleaned}"


def _adr_0005_names(span: str) -> list[str]:
    """Return each backtick-quoted ``*.py`` name in *span*, normalized."""
    return [
        _adr_0005_normalize_name(name)
        for name in re.findall(rf"`({_ADR_SCRIPT_NAME})`", span)
    ]


def _adr_0005_amendment_sections(adr_text: str) -> list[str]:
    """Split *adr_text* into sections at ``## Amendment (...)`` headings.

    Text before the first heading is dropped: ADR-0005 Rule 2 only
    documents ``HELPER_CONSUMERS`` pairs inside amendment sections, so
    that leading text carries no pairs to recognize. Each section ends
    at the next level-2 heading (whether an amendment or a non-amendment
    heading such as ``## Related Documents``) or at the end of the document.
    """
    sections: list[str] = []
    for heading in _ADR_AMENDMENT_HEADING.finditer(adr_text):
        next_heading = _ADR_SECTION_HEADING.search(adr_text, heading.end())
        end = next_heading.start() if next_heading else len(adr_text)
        sections.append(adr_text[heading.end() : end])
    return sections


def _adr_0005_section_pairs(section: str) -> set[tuple[str, str]]:
    """Return every (helper, consumer) pair *section* documents."""
    pairs: set[tuple[str, str]] = set()

    for match in _ADR_CLUSTER_LIST.finditer(section):
        helper = _adr_0005_normalize_name(match.group(1))
        for consumer in _adr_0005_names(match.group(2)):
            pairs.add((helper, consumer))

    for match in _ADR_DECLARES_IN.finditer(section):
        consumer = _adr_0005_normalize_name(match.group(1))
        helper = _adr_0005_normalize_name(match.group(2))
        pairs.add((helper, consumer))

    for match in _ADR_GAINS_CLAUSE.finditer(section):
        consumers = _adr_0005_names(match.group("consumers"))
        explicit_helpers = _adr_0005_names(match.group("helpers"))
        if explicit_helpers:
            helpers = explicit_helpers
        else:
            # A collective "all N shared helpers" reference: resolve it
            # against the shared-helper names this sentence already
            # introduced by possessive mention, excluding the module
            # whose own ``HELPER_CONSUMERS`` dict is "gaining" a
            # consumer -- it is never itself a shared helper.
            sentence_start = 0
            for end_match in _ADR_SENTENCE_END.finditer(section, 0, match.start()):
                if end_match.group("period"):
                    sentence_start = end_match.end()
            window = section[sentence_start : match.start()]
            adjacent_owner = re.search(
                rf"`({_ADR_SCRIPT_NAME})`'s(?:\s+own)?\s*\Z", window
            )
            fallback_owner_matches = list(
                re.finditer(
                    rf"`({_ADR_SCRIPT_NAME})`'s\s+(?:own\s+)?(?:(?:module|check|allowlist|dict)\b|`HELPER_CONSUMERS`)",
                    window,
                )
            )
            owner_match = adjacent_owner or (
                fallback_owner_matches[-1] if fallback_owner_matches else None
            )
            owner = (
                _adr_0005_normalize_name(owner_match.group(1)) if owner_match else None
            )
            pre_owner = window[: adjacent_owner.start()] if adjacent_owner else window
            helper_clause_text = re.sub(
                r"(?:,\s*(?:so|and)|;|\b(?:so|and))\s*$", "", pre_owner
            ).rstrip()
            delimiters = list(re.finditer(r";\s*|,\s*so\s+", helper_clause_text))
            helper_window = (
                helper_clause_text[delimiters[-1].end() :]
                if delimiters
                else helper_clause_text
            )
            helpers = [
                name
                for name in (
                    _adr_0005_normalize_name(name)
                    for name in _ADR_POSSESSIVE_NAME.findall(helper_window)
                )
                if name != owner
            ]
            count_token = match.group("collective_count")
            expected_count = (
                int(count_token)
                if count_token and count_token.isdigit()
                else _WORD_TO_NUM.get(count_token.lower())
                if count_token
                else None
            )
            if expected_count is None or len(helpers) != expected_count:
                helpers = []
        for helper in helpers:
            for consumer in consumers:
                pairs.add((helper, consumer))

    for match in _ADR_BOTH_HELPERS.finditer(section):
        consumer = _adr_0005_normalize_name(match.group(1))
        for helper in (
            _adr_0005_normalize_name(match.group(2)),
            _adr_0005_normalize_name(match.group(3)),
        ):
            pairs.add((helper, consumer))

    return pairs


def _adr_0005_documented_helper_consumer_pairs(adr_text: str) -> set[tuple[str, str]]:
    """Return every (helper, consumer) pair ADR-0005's text documents.

    Each ``## Amendment (...)`` section is parsed independently (see
    the module-level comment above for the grammatical shapes
    recognized and why parsing is section-scoped).
    """
    pairs: set[tuple[str, str]] = set()
    for section in _adr_0005_amendment_sections(adr_text):
        pairs |= _adr_0005_section_pairs(section)
    return pairs


class CheckCliTests(unittest.TestCase):
    """Tests for the command-line entry point."""

    def setUp(self) -> None:
        """Create an isolated repository root for each test."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.config_path = self.root / ".pre-commit-config.yaml"

    def run_cli(self) -> subprocess.CompletedProcess[str]:
        """Run the checker CLI against the temporary gate configuration."""
        return subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "check_gate_invariant.py"),
                "--config",
                str(self.config_path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_accepts_valid_configuration(self) -> None:
        """Exit 0 and print the passed line for a valid configuration."""
        self.config_path.write_text(
            gate_config(PINNED_PYTHON_HOOKS, PYGREP_HOOK), encoding="utf-8"
        )

        result = self.run_cli()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("GATE INVARIANT PASSED", result.stdout)
        self.assertIn("3 hook(s)", result.stdout)
        self.assertEqual("", result.stderr)

    def test_cli_rejects_remote_repository(self) -> None:
        """Exit 1 and print one ERROR diagnostic per violation to stderr."""
        self.config_path.write_text(REMOTE_REPO_CONFIG, encoding="utf-8")

        result = self.run_cli()

        self.assertEqual(1, result.returncode)
        self.assertIn("ERROR: ", result.stderr)
        self.assertIn("https://github.com/pre-commit/pre-commit-hooks", result.stderr)
        self.assertEqual("", result.stdout)


class RepositoryConfigTests(unittest.TestCase):
    """Tests for the repository's own gate configuration."""

    def test_repository_gate_configuration_satisfies_the_invariant(self) -> None:
        """The repository gate configuration must pass the invariant."""
        report = checker.check_config(checker.REPO_ROOT / checker.DEFAULT_CONFIG_NAME)

        self.assertEqual([], report.diagnostics)

    def test_check_gate_invariant_does_not_import_yaml_at_module_scope(self) -> None:
        """Importing ``scripts.check_gate_invariant`` must not eagerly load yaml.

        PyYAML is deferred into ``_load_config`` (issue #873) precisely so
        that ``ALLOWED_DEFERRED_IMPORTS``'s own entry for this module names a
        genuinely deferred import, not one that runs unconditionally at
        module import time. Running in a subprocess proves the claim without
        depending on whether an earlier test in this process already imported
        this module (and thus ``yaml``) into ``sys.modules``.
        """
        command = [
            sys.executable,
            "-c",
            (
                "import sys, scripts.check_gate_invariant; "
                "sys.exit(0 if 'yaml' not in sys.modules else 1)"
            ),
        ]
        result = subprocess.run(command, cwd=REPO_ROOT, check=False)
        self.assertEqual(0, result.returncode, "yaml was imported at module scope")

    def test_allowed_deferred_imports_keys_are_documented(self) -> None:
        """Every ``ALLOWED_DEFERRED_IMPORTS`` key must be named in the docstring.

        The module docstring is the only place a maintainer reading the
        module top-to-bottom learns which files are vetted to defer a
        non-standard-library import; an entry missing from it is
        undocumented, the gap issue #873 fixed for
        ``scripts/check_gate_invariant.py`` itself.
        """
        docstring = checker.__doc__ or ""
        for path in checker.ALLOWED_DEFERRED_IMPORTS:
            self.assertIn(path, docstring, f"{path} missing from module docstring")

    def test_repository_lint_wrapper_scan_is_detected(self) -> None:
        """The gate's own directory scan must be visible to the invariant.

        If detection stopped recognizing the real ``test_lint.py`` glob,
        the files-trigger rule would pass vacuously.
        """
        source = (REPO_ROOT / "scripts" / "test_lint.py").read_text(encoding="utf-8")
        tree = ast.parse(source)

        scans = checker._scripts_scan_patterns(tree, "scripts/test_lint.py")

        self.assertIn(("scripts", "*.py", True), scans)

    def _assert_hook_fires(
        self,
        hook: dict,
        data: dict,
        rel_path: Path,
        target_path: str,
        target_tags: set[str],
        hook_id: str | None = None,
    ) -> None:
        """Assert pre-commit's matching rules fire *hook* on *target_path*.

        A hook only fires on a path when it matches ``files:``, does
        NOT match ``exclude:`` (hook-level or top-level), and, if
        ``types:``/``types_or:``/``exclude_types:`` is set (hook-level
        or top-level), the path's identify tags satisfy it.
        pre-commit's ``types:`` filter uses AND semantics (every
        listed tag must match the path), ``types_or:`` uses OR
        semantics (at least one tag must match), and
        ``exclude_types:`` disables the hook if any listed tag matches
        the path.

        ``exclude``/``top_level_exclude`` must be checked for ``is not
        None`` rather than truthiness: pre-commit and ``re.search``
        treat an explicit empty string as matching every path, but
        Python's ``"" or ""`` truthiness treats it the same as an
        absent key, silently skipping the assertion (issue #896,
        maintainer observation N1 on PR #874). Omitting
        ``exclude_types`` left a parallel silent gap: a future edit
        adding ``exclude_types: [go]`` would disable the hook for
        ``taxonomy.go`` with nothing here to catch it (issue #896,
        maintainer observation T1 on PR #874).

        *hook_id* names the hook in failure messages; if omitted, the
        hook's own ``id`` field is used (falling back to ``"hook"``),
        so this helper is shared across callers checking different
        hooks (issue #921).
        """
        effective_id = hook_id or hook.get("id", "hook")

        files_regex = hook.get("files", "")
        self.assertTrue(
            isinstance(files_regex, str) and re.search(files_regex, target_path),
            f"{effective_id} 'files' regex {files_regex!r} in "
            f"{rel_path} does not match {target_path}",
        )

        hook_exclude = hook.get("exclude")
        if hook_exclude is not None:
            self.assertFalse(
                re.search(hook_exclude, target_path),
                f"{effective_id} 'exclude' regex {hook_exclude!r} in "
                f"{rel_path} matches {target_path}, which would "
                "disable the hook for it",
            )

        top_level_exclude = data.get("exclude")
        if top_level_exclude is not None:
            self.assertFalse(
                re.search(top_level_exclude, target_path),
                f"top-level 'exclude' regex {top_level_exclude!r} in "
                f"{rel_path} matches {target_path}, which would "
                "disable the hook for it",
            )

        types = hook.get("types") or []
        if types:
            self.assertTrue(
                set(types) <= target_tags,
                f"{effective_id} 'types' filter {types!r} in "
                f"{rel_path} requires tags not satisfied by "
                f"{target_path} (path tags: {sorted(target_tags)})",
            )

        types_or = hook.get("types_or") or []
        if types_or:
            self.assertTrue(
                bool(set(types_or) & target_tags),
                f"{effective_id} 'types_or' filter {types_or!r} in "
                f"{rel_path} shares no tag with {target_path} "
                f"(path tags: {sorted(target_tags)})",
            )

        exclude_types = hook.get("exclude_types") or []
        if exclude_types:
            self.assertTrue(
                set(exclude_types).isdisjoint(target_tags),
                f"{effective_id} 'exclude_types' filter {exclude_types!r} in "
                f"{rel_path} excludes tags possessed by {target_path} "
                f"(path tags: {sorted(target_tags)})",
            )

        top_level_exclude_types = data.get("exclude_types") or []
        if top_level_exclude_types:
            self.assertTrue(
                set(top_level_exclude_types).isdisjoint(target_tags),
                f"top-level 'exclude_types' filter {top_level_exclude_types!r} "
                f"in {rel_path} excludes tags possessed by {target_path} "
                f"(path tags: {sorted(target_tags)})",
            )

    def _find_hook(self, data: dict, hook_id: str, config_name: str | Path) -> dict:
        """Find and return the unique hook with *hook_id* in *data*.

        Raises ``AssertionError`` (via ``self.assertEqual``) if the
        hook is missing or defined more than once in *data*, with a
        diagnostic naming *hook_id* and *config_name*. Shared across
        the hook-lookup call sites in this class to standardize that
        diagnostic instead of repeating the lookup and assertion at
        each site (issue #1058).
        """
        hooks = [
            hook
            for repo in data.get("repos") or []
            if isinstance(repo, dict)
            for hook in repo.get("hooks") or []
            if isinstance(hook, dict) and hook.get("id") == hook_id
        ]
        self.assertEqual(
            1,
            len(hooks),
            f"Expected exactly one {hook_id} hook in {config_name}",
        )
        return hooks[0]

    def test_find_hook_helper_behavior(self) -> None:
        """``_find_hook`` must find a unique hook and reject 0 or 2+ matches.

        Covers the three cases the shared helper must handle correctly
        since every hook-lookup call site in this class now depends on
        it (issue #1058): a unique match is returned, a missing hook
        raises ``AssertionError`` with the standardized diagnostic, and
        a duplicated hook raises the same diagnostic rather than
        silently picking one.
        """
        target_hook = {"id": "some-hook", "files": r"\.py$"}
        data = {"repos": [{"hooks": [target_hook]}]}

        self.assertIs(target_hook, self._find_hook(data, "some-hook", "config.yaml"))

        with self.assertRaisesRegex(
            AssertionError, "Expected exactly one missing-hook hook in config.yaml"
        ):
            self._find_hook(data, "missing-hook", "config.yaml")

        duplicated_data = {"repos": [{"hooks": [target_hook, dict(target_hook)]}]}
        with self.assertRaisesRegex(
            AssertionError, "Expected exactly one some-hook hook in config.yaml"
        ):
            self._find_hook(duplicated_data, "some-hook", "config.yaml")

    def test_find_hook_handles_null_repos_and_hooks(self) -> None:
        """``_find_hook`` must fail closed, not raise, on null YAML values.

        ``yaml.safe_load`` maps an explicit or implicit null value
        (``repos: null``, ``hooks: ~``, or a key with no value) to
        ``None``, so ``dict.get(key, default)`` returns ``None`` rather
        than the fallback. Iterating that ``None`` used to raise
        ``TypeError: 'NoneType' object is not iterable`` instead of the
        intended ``AssertionError`` diagnostic (issue #1185, sibling to
        the guard applied for issue #998 in ``scripts/lint.py``'s
        ``_as_list`` and
        ``scripts/test_check_agents_governance.py``'s
        ``_get_agents_governance_hook``).
        """
        malformed_data = [
            {"repos": None},
            {"repos": [{"repo": "local", "hooks": None}]},
            {"repos": [None]},
        ]
        for data in malformed_data:
            with (
                self.subTest(data=data),
                self.assertRaisesRegex(
                    AssertionError, "Expected exactly one any-hook hook in config.yaml"
                ),
            ):
                self._find_hook(data, "any-hook", "config.yaml")

    def test_harness_integrity_hook_triggers_on_taxonomy(self) -> None:
        """The harness-integrity hook must fire on taxonomy.go edits.

        ``check_gate_invariant`` only validates ADR-0005 rules and
        glob-scanned ``scripts/`` triggers; it is blind to a fixed
        external dependency like
        ``validator/internal/taxonomy/taxonomy.go`` (issue #798). This
        guards the ``files:`` trigger added by PR #787 directly, so a
        future edit that drops the branch from either gate
        configuration fails here instead of silently passing parity
        and gate-invariant checks.

        Checking ``files:`` alone leaves a silent failure mode: a
        future edit adding ``exclude: taxonomy``, ``types: [python]``,
        ``types: [go, symlink]``, or ``exclude_types: [go]`` to this
        hook would disable it for ``taxonomy.go`` while this test kept
        passing (issues #825, #896). See
        ``_assert_hook_fires`` for the full matching
        semantics this guards.
        """
        target_path = "validator/internal/taxonomy/taxonomy.go"
        target_full_path = checker.REPO_ROOT / target_path
        target_tags: set[str] = {"file", "non-executable", "text", "go"}
        if identify is not None and target_full_path.exists():
            target_tags = identify.tags_from_path(str(target_full_path))

        config_rel_paths = [
            Path(checker.DEFAULT_CONFIG_NAME),
            Path(".github") / "pre-commit-ci.yaml",
        ]

        for rel_path in config_rel_paths:
            full_path = checker.REPO_ROOT / rel_path
            data, error = checker._load_config(full_path)
            self.assertIsNone(error, f"Failed to load {rel_path}: {error}")
            self.assertIsNotNone(data)

            hook = self._find_hook(data, "harness-integrity", rel_path)

            self._assert_hook_fires(hook, data, rel_path, target_path, target_tags)

    def test_harness_integrity_hook_trigger_guard_rejects_empty_exclude(self) -> None:
        """The trigger guard must reject an explicit ``exclude: ""``.

        Python's ``"" or ""`` truthiness treats an explicit empty
        exclude the same as an absent one, but pre-commit and
        ``re.search`` treat an empty pattern as matching every path.
        A hook-level or top-level ``exclude: ""`` must fail the
        trigger guard, not pass it silently (issue #896, maintainer
        observation N1 on PR #874).
        """
        target_path = "validator/internal/taxonomy/taxonomy.go"
        target_tags = {"file", "non-executable", "text", "go"}
        rel_path = Path(checker.DEFAULT_CONFIG_NAME)
        base_hook = {"files": r"taxonomy\.go$"}

        with self.assertRaises(AssertionError):
            self._assert_hook_fires(
                {**base_hook, "exclude": ""}, {}, rel_path, target_path, target_tags
            )

        with self.assertRaises(AssertionError):
            self._assert_hook_fires(
                base_hook, {"exclude": ""}, rel_path, target_path, target_tags
            )

        # A merely-absent exclude must not raise.
        self._assert_hook_fires(base_hook, {}, rel_path, target_path, target_tags)

    def test_harness_integrity_hook_trigger_guard_rejects_overlapping_exclude_types(
        self,
    ) -> None:
        """The trigger guard must reject an overlapping ``exclude_types``.

        Issue #825 added ``types``/``types_or`` coverage but omitted
        ``exclude_types``, a pre-commit filter that disables a hook
        for any path whose identify tags intersect the listed types.
        A hook-level or top-level ``exclude_types`` entry overlapping
        the target path's tags (e.g. ``go``) must fail the trigger
        guard (issue #896, maintainer observation T1 on PR #874).
        """
        target_path = "validator/internal/taxonomy/taxonomy.go"
        target_tags = {"file", "non-executable", "text", "go"}
        rel_path = Path(checker.DEFAULT_CONFIG_NAME)
        base_hook = {"files": r"taxonomy\.go$"}

        with self.assertRaises(AssertionError):
            self._assert_hook_fires(
                {**base_hook, "exclude_types": ["go"]},
                {},
                rel_path,
                target_path,
                target_tags,
            )

        with self.assertRaises(AssertionError):
            self._assert_hook_fires(
                base_hook,
                {"exclude_types": ["go"]},
                rel_path,
                target_path,
                target_tags,
            )

        # A disjoint exclude_types filter must not disable the hook.
        self._assert_hook_fires(
            {**base_hook, "exclude_types": ["python"]},
            {},
            rel_path,
            target_path,
            target_tags,
        )

    def _resolve_coordinator_target_tags(self, target_path: str) -> set[str]:
        """Assert *target_path* exists, then resolve its identify tags.

        The target must exist on disk: a deleted, renamed, or
        misspelled path must fail loudly here rather than silently
        falling back to generic tags and passing ``_assert_hook_fires``
        against a path string that names no real file (issue #1057).

        When ``identify`` is unavailable, the fallback tags are looked
        up by suffix in ``COORDINATOR_HARNESS_FALLBACK_TAGS`` rather
        than using one generic set for every path, so a filter like
        ``exclude_types: [shell]`` or ``exclude_types: [yaml]`` is
        still caught for the paths it actually affects (issue #1057).
        Every coordinator target path must have an entry in
        ``COORDINATOR_HARNESS_FALLBACK_TAGS``; unmapped suffixes fail
        loudly rather than defaulting silently to generic tags.
        """
        target_full_path = checker.REPO_ROOT / target_path
        self.assertTrue(
            target_full_path.is_file(),
            f"Coordinator harness target file does not exist on disk: {target_path}",
        )
        self.assertIn(
            target_full_path.suffix,
            COORDINATOR_HARNESS_FALLBACK_TAGS,
            f"Coordinator harness target suffix has no type-accurate fallback tags: {target_path}",
        )

        if identify is not None:
            return identify.tags_from_path(str(target_full_path))
        return set(COORDINATOR_HARNESS_FALLBACK_TAGS[target_full_path.suffix])

    def test_verify_harness_digest_hook_triggers_on_coordinator_harness_files(
        self,
    ) -> None:
        """The test-verify-harness-digest hook must fire on coordinator harness files.

        PR #1012 (issue #962) added live unit test coverage asserting
        that the committed ``harness_digest`` pin in
        ``.fullsend/config.yaml`` matches the four checked-in
        coordinator harness files, and widened the
        ``test-verify-harness-digest`` hook's ``files:`` trigger in
        ``.pre-commit-config.yaml`` to cover them, but added no
        regression test for the trigger itself.
        ``scripts/check_gate_invariant.py`` only validates ADR-0005
        rules and glob-scanned ``scripts/`` triggers, so it is blind
        to these fixed external paths under ``.fullsend/`` (issue
        #1021). A later edit to the hook's ``files:`` regex (or an
        added ``exclude:``/``types:``/``exclude_types:`` filter) could
        silently stop the hook from firing on any of these files while
        all other gate checks kept passing.

        Following the ``test_harness_integrity_hook_triggers_on_taxonomy``
        pattern (issue #825), checking ``files:`` alone leaves a silent
        failure mode, so each target path is also verified against
        hook-level and top-level ``exclude:`` and any
        ``types:``/``types_or:``/``exclude_types:`` filters via the
        shared ``_assert_hook_fires`` helper (issue #921).
        """
        config_path = checker.REPO_ROOT / checker.DEFAULT_CONFIG_NAME
        data, error = checker._load_config(config_path)
        self.assertIsNone(error, f"Failed to load {config_path}: {error}")
        self.assertIsNotNone(data)
        assert data is not None

        target_paths = [
            ".fullsend/harness/protobot-coordinator.yaml",
            ".fullsend/agents/protobot-coordinator.md",
            ".fullsend/scripts/pre-protobot-coordinator.sh",
            ".fullsend/scripts/post-protobot-coordinator.sh",
            ".fullsend/config.yaml",
        ]

        hook = self._find_hook(
            data, "test-verify-harness-digest", checker.DEFAULT_CONFIG_NAME
        )

        for target_path in target_paths:
            target_tags = self._resolve_coordinator_target_tags(target_path)

            self._assert_hook_fires(
                hook,
                data,
                Path(checker.DEFAULT_CONFIG_NAME),
                target_path,
                target_tags,
                hook_id="test-verify-harness-digest",
            )

    def test_verify_harness_digest_hook_coordinator_target_must_exist(
        self,
    ) -> None:
        """A missing coordinator target path must fail loudly, not silently.

        Before this fix, ``target_full_path.exists()`` guarded tag
        resolution: a deleted, renamed, or misspelled target path fell
        back to generic tags and ``_assert_hook_fires`` passed against
        a path string naming no real file (issue #1057). This exercises
        ``_resolve_coordinator_target_tags`` directly against a path
        that cannot exist on disk.
        """
        with self.assertRaises(AssertionError):
            self._resolve_coordinator_target_tags(
                ".fullsend/scripts/does-not-exist-coordinator.sh"
            )

    def test_verify_harness_digest_hook_coordinator_target_suffix_must_have_fallback(
        self,
    ) -> None:
        """A coordinator target with an unmapped suffix must fail loudly.

        Before this fix, ``_resolve_coordinator_target_tags`` silently
        defaulted to generic tags for unknown suffixes when ``identify``
        was unavailable (issue #1057). Suffixes without type-accurate
        fallback tags must fail loudly rather than reintroducing the
        fail-open gap.
        """
        with self.assertRaises(AssertionError):
            self._resolve_coordinator_target_tags("scripts/check_gate_invariant.py")

    def test_verify_harness_digest_hook_fallback_tags_detect_exclude_types_shell(
        self,
    ) -> None:
        """The shell-script fallback tags must catch ``exclude_types: [shell]``.

        Before this fix, an ``identify``-unavailable fallback resolved
        every coordinator target path to the generic
        ``{"file", "non-executable", "text"}`` tags. A hook-level or
        top-level ``exclude_types: ["shell"]`` filter would then
        silently disable the ``test-verify-harness-digest`` hook for
        the coordinator shell scripts while ``_assert_hook_fires`` kept
        passing (issue #1057). With ``identify`` mocked unavailable,
        the suffix-keyed fallback must still carry the ``shell`` tag so
        this guard rejects that filter.
        """
        target_path = ".fullsend/scripts/pre-protobot-coordinator.sh"
        rel_path = Path(checker.DEFAULT_CONFIG_NAME)
        base_hook = {"files": r"pre-protobot-coordinator\.sh$"}

        with unittest.mock.patch.object(sys.modules[__name__], "identify", None):
            target_tags = self._resolve_coordinator_target_tags(target_path)

        with self.assertRaises(AssertionError):
            self._assert_hook_fires(
                {**base_hook, "exclude_types": ["shell"]},
                {},
                rel_path,
                target_path,
                target_tags,
            )

        # A disjoint exclude_types filter must not disable the hook.
        self._assert_hook_fires(
            {**base_hook, "exclude_types": ["python"]},
            {},
            rel_path,
            target_path,
            target_tags,
        )

    def test_verify_harness_digest_hook_fallback_tags_detect_exclude_types_yaml(
        self,
    ) -> None:
        """The YAML fallback tags must catch ``exclude_types: [yaml]``.

        Mirrors
        ``test_verify_harness_digest_hook_fallback_tags_detect_exclude_types_shell``
        for the YAML coordinator configuration paths (issue #1057):
        with ``identify`` mocked unavailable, the suffix-keyed fallback
        must still carry the ``yaml`` tag so an
        ``exclude_types: ["yaml"]`` filter is caught instead of passing
        silently.
        """
        target_path = ".fullsend/config.yaml"
        rel_path = Path(checker.DEFAULT_CONFIG_NAME)
        base_hook = {"files": r"config\.yaml$"}

        with unittest.mock.patch.object(sys.modules[__name__], "identify", None):
            target_tags = self._resolve_coordinator_target_tags(target_path)

        with self.assertRaises(AssertionError):
            self._assert_hook_fires(
                {**base_hook, "exclude_types": ["yaml"]},
                {},
                rel_path,
                target_path,
                target_tags,
            )

        # A disjoint exclude_types filter must not disable the hook.
        self._assert_hook_fires(
            {**base_hook, "exclude_types": ["python"]},
            {},
            rel_path,
            target_path,
            target_tags,
        )

    def test_verify_harness_digest_hook_fallback_tags_detect_exclude_types_markdown(
        self,
    ) -> None:
        """The markdown fallback tags must catch ``exclude_types: [markdown]``.

        Mirrors
        ``test_verify_harness_digest_hook_fallback_tags_detect_exclude_types_shell``
        for the markdown coordinator agent definition path (issue #1057):
        with ``identify`` mocked unavailable, the suffix-keyed fallback
        must still carry the ``markdown`` tag so an
        ``exclude_types: ["markdown"]`` filter is caught instead of passing
        silently.
        """
        target_path = ".fullsend/agents/protobot-coordinator.md"
        rel_path = Path(checker.DEFAULT_CONFIG_NAME)
        base_hook = {"files": r"protobot-coordinator\.md$"}

        with unittest.mock.patch.object(sys.modules[__name__], "identify", None):
            target_tags = self._resolve_coordinator_target_tags(target_path)

        with self.assertRaises(AssertionError):
            self._assert_hook_fires(
                {**base_hook, "exclude_types": ["markdown"]},
                {},
                rel_path,
                target_path,
                target_tags,
            )

        # A disjoint exclude_types filter must not disable the hook.
        self._assert_hook_fires(
            {**base_hook, "exclude_types": ["python"]},
            {},
            rel_path,
            target_path,
            target_tags,
        )

    def _assert_helper_consumers_documented(
        self, helper_consumers: dict[str, frozenset[str]], adr_text: str
    ) -> None:
        """Assert every (helper, consumer) pair in *helper_consumers* is
        documented as a pair in *adr_text* per ADR-0005 Rule 2.

        Unlike independently testing whether the helper and the
        consumer each appear somewhere in the document, this requires
        both names to co-occur in a recognized documentation sentence,
        so pairing an existing consumer with an unrelated helper does
        not pass merely because each name independently appears
        elsewhere in the document (issue #916).
        """
        documented = _adr_0005_documented_helper_consumer_pairs(adr_text)
        for helper, consumers in helper_consumers.items():
            for consumer in sorted(consumers):
                self.assertIn(
                    (helper, consumer),
                    documented,
                    f'HELPER_CONSUMERS pair ("{helper}", "{consumer}") is not '
                    "documented in docs/decisions/0005-commit-hook-framework.md; "
                    "append an amendment block naming both the helper and the "
                    "consumer together per ADR-0005 Rule 2.",
                )

    def test_helper_consumers_match_adr_0005_amendments(self) -> None:
        """Every ``HELPER_CONSUMERS`` entry must be documented in ADR-0005.

        The comment preceding ``HELPER_CONSUMERS`` in
        ``check_gate_invariant.py`` and ADR-0005 Rule 2 both say the
        allowlist stays small and that a new entry needs an ADR-0005
        amendment. Nothing previously enforced that: PR #818 added a
        ``HELPER_CONSUMERS`` entry without an amendment, and review
        agents missed the gap (issue #838). A first fix (PR #903) tested
        the helper and the consumer's presence in the document
        independently, so pairing an existing consumer with an unrelated
        helper passed silently whenever both names happened to appear
        anywhere in the 1,700-line document (issue #916). This test
        requires the specific pair to be documented together, turning
        the governance requirement into a deterministic, offline check
        so a future ``HELPER_CONSUMERS`` addition -- or an existing
        entry re-paired with an unamended helper -- fails here instead
        of only on human review.
        """
        adr_path = (
            checker.REPO_ROOT / "docs" / "decisions" / "0005-commit-hook-framework.md"
        )
        adr_text = adr_path.read_text(encoding="utf-8")

        self._assert_helper_consumers_documented(checker.HELPER_CONSUMERS, adr_text)

    def test_helper_consumers_rejects_unamended_pairing_with_unrelated_helper(
        self,
    ) -> None:
        """An unamended (helper, consumer) pairing must fail, naming both.

        Review Agent 2 on PR #903 (issue #916) demonstrated the
        whole-document substring search's vulnerability by pairing the
        existing consumer ``scripts/check_markdown_atx_headings.py``
        with the unrelated, unamended helper ``scripts/git_base.py`` in
        ``HELPER_CONSUMERS``: both names already appear independently
        elsewhere in ADR-0005, so the old check passed silently. This
        reproduces that exact pairing and requires it to fail.
        """
        adr_path = (
            checker.REPO_ROOT / "docs" / "decisions" / "0005-commit-hook-framework.md"
        )
        adr_text = adr_path.read_text(encoding="utf-8")
        mutated = dict(checker.HELPER_CONSUMERS)
        mutated["scripts/git_base.py"] = mutated["scripts/git_base.py"] | frozenset(
            {"scripts/check_markdown_atx_headings.py"}
        )

        with self.assertRaises(AssertionError) as context:
            self._assert_helper_consumers_documented(mutated, adr_text)

        self.assertIn("scripts/git_base.py", str(context.exception))
        self.assertIn("scripts/check_markdown_atx_headings.py", str(context.exception))

    def test_helper_consumers_rejects_pairing_that_only_shares_an_unrelated_paragraph(
        self,
    ) -> None:
        """An unamended pairing sharing an unrelated paragraph must fail.

        The #854 amendment's ``ALLOWED_DEFERRED_IMPORTS`` paragraph
        mentions ``scripts/ci.py`` and
        ``scripts/check_markdown_atx_headings.py`` together while also
        mentioning ``HELPER_CONSUMERS`` in passing, but it does not
        document a consumer relationship between them. A paragraph- or
        block-scoped co-occurrence check would pass this pairing
        incorrectly; only a check anchored to an actual documentation
        sentence catches it.
        """
        adr_path = (
            checker.REPO_ROOT / "docs" / "decisions" / "0005-commit-hook-framework.md"
        )
        adr_text = adr_path.read_text(encoding="utf-8")
        mutated = dict(checker.HELPER_CONSUMERS)
        mutated["scripts/ci.py"] = mutated["scripts/ci.py"] | frozenset(
            {"scripts/check_markdown_atx_headings.py"}
        )

        with self.assertRaises(AssertionError) as context:
            self._assert_helper_consumers_documented(mutated, adr_text)

        self.assertIn("scripts/ci.py", str(context.exception))
        self.assertIn("scripts/check_markdown_atx_headings.py", str(context.exception))

    def test_helper_consumers_amendment_removal_breaks_its_introduced_pairs(
        self,
    ) -> None:
        """Removing an amendment block must fail for the pairs it introduced.

        PR #903's development notes (issue #916) observed that
        temporarily removing the ``[Amended December 2026, #801]`` block
        did not fail the prior, whole-document-search test. Removing the
        #819 amendment section here must fail for the pairs that section
        introduced.

        Asserting against the specific pairs #819 introduced, rather
        than the full ``HELPER_CONSUMERS`` dictionary, isolates this
        mutation test: an unrelated documentation defect elsewhere in
        ``HELPER_CONSUMERS`` would otherwise fail this assertion for a
        pair the #819 removal never touched, concealing whether the
        removal itself was actually detected (issue #930).
        """
        adr_path = (
            checker.REPO_ROOT / "docs" / "decisions" / "0005-commit-hook-framework.md"
        )
        adr_text = adr_path.read_text(encoding="utf-8")
        without_819 = re.sub(
            r"## Amendment \(December 2026, #819\).*?(?=\n## Amendment)",
            "",
            adr_text,
            flags=re.DOTALL,
        )
        self.assertNotEqual(
            adr_text, without_819, "the #819 amendment section was not found to remove"
        )
        introduced_819 = {
            "scripts/markdown_fence.py": frozenset(
                ["scripts/check_markdown_line_length.py"]
            ),
            "scripts/frontmatter.py": frozenset(
                ["scripts/check_markdown_line_length.py"]
            ),
            "scripts/markdown_scan.py": frozenset(
                [
                    "scripts/check_markdown_atx_headings.py",
                    "scripts/check_markdown_line_length.py",
                ]
            ),
        }

        # Verify the fixture matches the exact set of pairs parsed from the
        # #819 amendment section so no introduced pair is silently omitted.
        expected_pairs = {
            (helper, consumer)
            for helper, consumers in introduced_819.items()
            for consumer in consumers
        }
        removed_pairs = _adr_0005_documented_helper_consumer_pairs(
            adr_text
        ) - _adr_0005_documented_helper_consumer_pairs(without_819)
        self.assertEqual(expected_pairs, removed_pairs)

        with self.assertRaises(AssertionError) as context:
            self._assert_helper_consumers_documented(introduced_819, without_819)

        self.assertIn("scripts/check_markdown_line_length.py", str(context.exception))

        for helper, consumer in sorted(expected_pairs):
            with self.assertRaises(AssertionError) as context:
                self._assert_helper_consumers_documented(
                    {helper: frozenset([consumer])}, without_819
                )
            self.assertIn(consumer, str(context.exception))

    def test_adr_0005_documented_helper_consumer_pairs_supports_collective_phrasing(
        self,
    ) -> None:
        """The parser must resolve a collective "all N shared helpers" clause.

        The #856 amendment originally documented three pairs with a
        single collective sentence ("`HELPER_CONSUMERS` gains `<consumer>`
        as a declared consumer of all three shared helpers") rather than
        one explicit sentence per pair. PR #922's hardcoded, per-issue
        regexes could not parse that natural phrasing, which broke `main`
        within seconds of a sibling PR merging it (issue #930). The parser
        must resolve the collective reference against the shared-helper
        names the same sentence already introduced by possessive mention,
        without a maintainer having to rephrase the amendment to match a
        new hardcoded pattern.
        """
        sample_text = (
            "## Amendment (December 2026, #856)\n\n"
            "The check imports `scripts/markdown_fence.py`'s `fenced_code_mask`, "
            "`scripts/frontmatter.py`'s `split_frontmatter`, and "
            "`scripts/markdown_scan.py`'s `find_repo_markdown_files` and "
            "`relative_posix_path` inside function bodies rather than at module "
            "scope, so `scripts/check_gate_invariant.py`'s `HELPER_CONSUMERS` gains "
            "`scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all three shared helpers.\n"
        )

        pairs = _adr_0005_documented_helper_consumer_pairs(sample_text)

        expected = {
            ("scripts/markdown_fence.py", "scripts/check_markdown_emphasis_style.py"),
            ("scripts/frontmatter.py", "scripts/check_markdown_emphasis_style.py"),
            ("scripts/markdown_scan.py", "scripts/check_markdown_emphasis_style.py"),
        }
        self.assertTrue(
            expected.issubset(pairs), f"Missing parsed pairs: {expected - pairs}"
        )
        self.assertNotIn(
            (
                "scripts/check_gate_invariant.py",
                "scripts/check_markdown_emphasis_style.py",
            ),
            pairs,
            "the module whose HELPER_CONSUMERS dict is gaining a consumer must not "
            "be treated as one of the shared helpers it names",
        )

    def test_adr_0005_collective_phrasing_sentence_boundary_unquoted_script_name(
        self,
    ) -> None:
        """An unquoted bare script name ending a prior sentence must not bleed helpers.

        When resolving a collective "all N shared helpers" clause, the
        sentence-boundary scan must recognize a sentence-ending period
        immediately following an unquoted bare script name (e.g.
        ``scripts/trailing.py.``) so the possessive-mention window does not
        bleed backward into earlier sentences and pick up unrelated
        possessive script mentions as shared helpers.
        """
        sample_text = (
            "## Amendment (December 2026, #856)\n\n"
            "An earlier sentence introduced `scripts/unrelated_helper.py`'s `some_func` "
            "and concluded near scripts/trailing.py. "
            "The check imports `scripts/markdown_fence.py`'s `fenced_code_mask`, "
            "`scripts/frontmatter.py`'s `split_frontmatter`, and "
            "`scripts/markdown_scan.py`'s `find_repo_markdown_files` and "
            "`relative_posix_path` inside function bodies rather than at module "
            "scope, so `scripts/check_gate_invariant.py`'s `HELPER_CONSUMERS` gains "
            "`scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all three shared helpers.\n"
        )

        pairs = _adr_0005_documented_helper_consumer_pairs(sample_text)

        expected = {
            ("scripts/markdown_fence.py", "scripts/check_markdown_emphasis_style.py"),
            ("scripts/frontmatter.py", "scripts/check_markdown_emphasis_style.py"),
            ("scripts/markdown_scan.py", "scripts/check_markdown_emphasis_style.py"),
        }
        self.assertEqual(expected, pairs)
        self.assertNotIn(
            (
                "scripts/unrelated_helper.py",
                "scripts/check_markdown_emphasis_style.py",
            ),
            pairs,
            "an unrelated helper from a prior sentence ending in an unquoted "
            "script name must not be included by collective phrasing",
        )

    def test_adr_0005_collective_phrasing_sentence_boundary_unmatched_backtick(
        self,
    ) -> None:
        """An unmatched backtick in an earlier sentence must not swallow sentence boundaries.

        When resolving a collective "all N shared helpers" clause, an
        unmatched opening backtick in an earlier sentence or paragraph
        must not pair with subsequent backticks across lines to swallow
        sentence-ending periods into a bogus code span, causing the
        possessive-mention window to bleed backward into unrelated
        sentences.
        """
        sample_text = (
            "## Amendment (December 2026, #856)\n\n"
            "An earlier sentence introduced `scripts/unrelated_helper.py`'s `some_func` "
            "and contained an unmatched ` backtick.\n"
            "The check imports `scripts/markdown_fence.py`'s `fenced_code_mask`, "
            "`scripts/frontmatter.py`'s `split_frontmatter`, and "
            "`scripts/markdown_scan.py`'s `find_repo_markdown_files` and "
            "`relative_posix_path` inside function bodies rather than at module "
            "scope, so `scripts/check_gate_invariant.py`'s `HELPER_CONSUMERS` gains "
            "`scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all three shared helpers.\n"
        )

        pairs = _adr_0005_documented_helper_consumer_pairs(sample_text)

        expected = {
            ("scripts/markdown_fence.py", "scripts/check_markdown_emphasis_style.py"),
            ("scripts/frontmatter.py", "scripts/check_markdown_emphasis_style.py"),
            ("scripts/markdown_scan.py", "scripts/check_markdown_emphasis_style.py"),
        }
        self.assertEqual(expected, pairs)
        self.assertNotIn(
            (
                "scripts/unrelated_helper.py",
                "scripts/check_markdown_emphasis_style.py",
            ),
            pairs,
            "an unrelated helper from an earlier sentence with an unmatched "
            "backtick must not be included by collective phrasing",
        )

    def test_adr_0005_collective_phrasing_same_sentence_unrelated_possessive_excluded(
        self,
    ) -> None:
        """An unrelated possessive earlier in the same sentence must not be swept.

        When resolving a collective "all N shared helpers" clause, the
        possessive-mention window must be narrowed to the helper-list clause
        introducing the shared helpers, and the parsed count must match the
        stated number N, so an unrelated possessive mention earlier in the
        same sentence is excluded and only the genuine shared helpers are
        parsed.
        """
        sample_text_comma_so = (
            "## Amendment (December 2026, #856)\n\n"
            "An earlier clause mentioned `scripts/unrelated_helper.py`'s `some_func`, "
            "so the check imports `scripts/markdown_fence.py`'s `fenced_code_mask` and "
            "`scripts/frontmatter.py`'s `split_frontmatter` inside function bodies rather "
            "than at module scope, so `scripts/check_gate_invariant.py`'s `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all two shared helpers.\n"
        )
        sample_text_semicolon = (
            "## Amendment (December 2026, #856)\n\n"
            "An earlier clause mentioned `scripts/unrelated_helper.py`'s `some_func`; "
            "the check imports `scripts/markdown_fence.py`'s `fenced_code_mask` and "
            "`scripts/frontmatter.py`'s `split_frontmatter` inside function bodies rather "
            "than at module scope, so `scripts/check_gate_invariant.py`'s `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all two shared helpers.\n"
        )

        expected = {
            ("scripts/markdown_fence.py", "scripts/check_markdown_emphasis_style.py"),
            ("scripts/frontmatter.py", "scripts/check_markdown_emphasis_style.py"),
        }
        for sample_text in (sample_text_comma_so, sample_text_semicolon):
            pairs = _adr_0005_documented_helper_consumer_pairs(sample_text)
            self.assertEqual(expected, pairs)
            self.assertNotIn(
                (
                    "scripts/unrelated_helper.py",
                    "scripts/check_markdown_emphasis_style.py",
                ),
                pairs,
                "an unrelated possessive earlier in the same sentence must not be "
                "included by collective phrasing",
            )

    def test_adr_0005_collective_phrasing_same_sentence_owner_possessive_earlier(
        self,
    ) -> None:
        """An owner's possessive earlier in the same sentence must be excluded.

        When resolving a collective "all N shared helpers" clause, the
        owner module must be excluded even when its possessive mention
        appears earlier in the same sentence rather than immediately adjacent
        to HELPER_CONSUMERS, so the owner is never mistaken for one of the
        shared helpers.
        """
        sample_text_adjacent_hc = (
            "## Amendment (December 2026, #856)\n\n"
            "An earlier clause mentioned `scripts/owner.py`'s `some_func`, "
            "so the check imports `scripts/markdown_fence.py`'s `fenced_code_mask` and "
            "`scripts/frontmatter.py`'s `split_frontmatter` inside function bodies rather "
            "than at module scope, so `scripts/owner.py`'s `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all two shared helpers.\n"
        )
        sample_text_earlier_only = (
            "## Amendment (December 2026, #856)\n\n"
            "Because `scripts/owner.py`'s own module now imports "
            "`scripts/markdown_fence.py`'s `fenced_code_mask` and "
            "`scripts/frontmatter.py`'s `split_frontmatter` inside function bodies rather "
            "than at module scope, `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all two shared helpers.\n"
        )

        expected = {
            ("scripts/markdown_fence.py", "scripts/check_markdown_emphasis_style.py"),
            ("scripts/frontmatter.py", "scripts/check_markdown_emphasis_style.py"),
        }
        for sample_text in (sample_text_adjacent_hc, sample_text_earlier_only):
            pairs = _adr_0005_documented_helper_consumer_pairs(sample_text)
            self.assertEqual(expected, pairs)
            self.assertNotIn(
                (
                    "scripts/owner.py",
                    "scripts/check_markdown_emphasis_style.py",
                ),
                pairs,
                "the module whose HELPER_CONSUMERS dict is gaining a consumer must not "
                "be treated as one of the shared helpers it names, even when its "
                "possessive mention appears earlier in the sentence",
            )

        sample_text_arbitrary_owner_adjacent = (
            "## Amendment (December 2026, #856)\n\n"
            "An earlier clause mentioned `scripts/helper_alpha.py`'s `some_func`, "
            "so the check imports `scripts/markdown_fence.py`'s `fenced_code_mask` and "
            "`scripts/frontmatter.py`'s `split_frontmatter` inside function bodies rather "
            "than at module scope, so `scripts/helper_alpha.py`'s `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all two shared helpers.\n"
        )
        sample_text_arbitrary_owner_earlier = (
            "## Amendment (December 2026, #856)\n\n"
            "Because `scripts/helper_alpha.py`'s own module now imports "
            "`scripts/markdown_fence.py`'s `fenced_code_mask` and "
            "`scripts/frontmatter.py`'s `split_frontmatter` inside function bodies rather "
            "than at module scope, `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all two shared helpers.\n"
        )
        for sample_text in (
            sample_text_arbitrary_owner_adjacent,
            sample_text_arbitrary_owner_earlier,
        ):
            pairs = _adr_0005_documented_helper_consumer_pairs(sample_text)
            self.assertEqual(expected, pairs)
            self.assertNotIn(
                (
                    "scripts/helper_alpha.py",
                    "scripts/check_markdown_emphasis_style.py",
                ),
                pairs,
                "an arbitrary owner path not containing 'owner' whose possessive appears "
                "earlier in the same sentence must be excluded",
            )

        sample_text_genuine_helper_owner = (
            "## Amendment (December 2026, #856)\n\n"
            "The check imports `scripts/markdown_fence.py`'s `fenced_code_mask` and "
            "`scripts/check_markdown_owner_style.py`'s `some_func` inside function bodies rather "
            "than at module scope, so `scripts/check_gate_invariant.py`'s `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all two shared helpers.\n"
        )
        expected_with_owner_helper = {
            ("scripts/markdown_fence.py", "scripts/check_markdown_emphasis_style.py"),
            (
                "scripts/check_markdown_owner_style.py",
                "scripts/check_markdown_emphasis_style.py",
            ),
        }
        pairs_with_owner_helper = _adr_0005_documented_helper_consumer_pairs(
            sample_text_genuine_helper_owner
        )
        self.assertEqual(expected_with_owner_helper, pairs_with_owner_helper)
        self.assertIn(
            (
                "scripts/check_markdown_owner_style.py",
                "scripts/check_markdown_emphasis_style.py",
            ),
            pairs_with_owner_helper,
            "a genuine helper whose path contains 'owner' must not be misidentified as the owner",
        )
        self.assertNotIn(
            (
                "scripts/check_gate_invariant.py",
                "scripts/check_markdown_emphasis_style.py",
            ),
            pairs_with_owner_helper,
            "the owning module whose HELPER_CONSUMERS gains a consumer must be excluded",
        )

        sample_text_two_owner_shaped_earlier = (
            "## Amendment (December 2026, #856)\n\n"
            "An earlier clause mentioned `scripts/other.py`'s check, "
            "so `scripts/check_gate_invariant.py`'s own module now imports "
            "`scripts/markdown_fence.py`'s `fenced_code_mask` and "
            "`scripts/frontmatter.py`'s `split_frontmatter` inside function bodies rather "
            "than at module scope, `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all two shared helpers.\n"
        )
        expected_two_owner_shaped = {
            ("scripts/markdown_fence.py", "scripts/check_markdown_emphasis_style.py"),
            ("scripts/frontmatter.py", "scripts/check_markdown_emphasis_style.py"),
        }
        pairs_two_owner_shaped = _adr_0005_documented_helper_consumer_pairs(
            sample_text_two_owner_shaped_earlier
        )
        self.assertEqual(expected_two_owner_shaped, pairs_two_owner_shaped)
        self.assertNotIn(
            (
                "scripts/check_gate_invariant.py",
                "scripts/check_markdown_emphasis_style.py",
            ),
            pairs_two_owner_shaped,
            "the true owner later in the sentence must be excluded",
        )
        self.assertNotIn(
            (
                "scripts/other.py",
                "scripts/check_markdown_emphasis_style.py",
            ),
            pairs_two_owner_shaped,
            "an unrelated owner-shaped possessive earlier in the sentence must not be excluded as the owner or included as a helper",
        )

    def test_adr_0005_collective_phrasing_supports_singular_shared_helper(
        self,
    ) -> None:
        """The parser must support singular 'all one shared helper' phrasing."""
        sample_text_word = (
            "## Amendment (December 2026, #856)\n\n"
            "Because `scripts/check_gate_invariant.py`'s own module now imports "
            "`scripts/markdown_fence.py`'s `fenced_code_mask` inside function bodies rather "
            "than at module scope, `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all one shared helper.\n"
        )
        sample_text_digit = (
            "## Amendment (December 2026, #856)\n\n"
            "Because `scripts/check_gate_invariant.py`'s own module now imports "
            "`scripts/markdown_fence.py`'s `fenced_code_mask` inside function bodies rather "
            "than at module scope, `HELPER_CONSUMERS` "
            "gains `scripts/check_markdown_emphasis_style.py` as a declared consumer of "
            "all 1 shared helper.\n"
        )
        expected = {
            ("scripts/markdown_fence.py", "scripts/check_markdown_emphasis_style.py"),
        }
        for sample_text in (sample_text_word, sample_text_digit):
            pairs = _adr_0005_documented_helper_consumer_pairs(sample_text)
            self.assertEqual(expected, pairs)
            self.assertNotIn(
                (
                    "scripts/check_gate_invariant.py",
                    "scripts/check_markdown_emphasis_style.py",
                ),
                pairs,
                "the owning module whose HELPER_CONSUMERS gains a consumer must be excluded",
            )

    def test_adr_0005_normalize_name_handles_redundant_relative_and_absolute_paths(
        self,
    ) -> None:
        """_adr_0005_normalize_name must normalize redundant relative and leading slashes."""
        self.assertEqual("scripts/foo.py", _adr_0005_normalize_name("./foo.py"))
        self.assertEqual("scripts/foo.py", _adr_0005_normalize_name("/scripts/foo.py"))
        self.assertEqual("scripts/foo.py", _adr_0005_normalize_name("foo.py"))
        self.assertEqual("scripts/foo.py", _adr_0005_normalize_name("scripts/foo.py"))
        self.assertEqual("tests/foo.py", _adr_0005_normalize_name("tests/foo.py"))
        self.assertEqual("tests/foo.py", _adr_0005_normalize_name("/tests/foo.py"))

    def test_adr_0005_amendment_sections_delimited_by_non_amendment_level2_heading(
        self,
    ) -> None:
        """A non-amendment level-2 heading must terminate the preceding amendment section.

        Level-2 headings such as ``## Related Documents`` exist between
        amendment headings in ADR-0005. Section-scoped parsing must treat any
        subsequent level-2 heading as a section boundary rather than folding
        non-amendment text into the preceding amendment section, so a stray
        (helper, consumer) pair in a non-amendment section cannot be accepted
        as documented.
        """
        sample_text = (
            "## Amendment (November 2026, #538)\n\n"
            "This amendment documents nothing.\n\n"
            "## Related Documents\n\n"
            "`scripts/markdown_scan.py` (consumers: `scripts/check_markdown_atx_headings.py`)\n\n"
            "## Amendment (December 2026, #671)\n\n"
            "This amendment also documents nothing.\n"
        )

        pairs = _adr_0005_documented_helper_consumer_pairs(sample_text)

        self.assertEqual(
            set(),
            pairs,
            "pairs appearing under non-amendment level-2 headings such as "
            "## Related Documents must not be attributed to an amendment",
        )

    def test_adr_0005_documented_helper_consumer_pairs_supports_multiple_explicit_helpers(
        self,
    ) -> None:
        """The parser must capture multiple explicit helpers in a gains clause.

        An amendment can list multiple explicit helpers joined by 'and'
        (or commas and 'and') without using the stricter 'both ... and'
        phrasing handled by ``_ADR_BOTH_HELPERS`` (e.g. ``HELPER_CONSUMERS``
        gains `<consumer>` as a declared consumer of `<helper1>` and
        `<helper2>`). The parser must capture all named helpers and document
        a pair for each one.
        """
        sample_text = (
            "## Amendment (December 2026, #999)\n\n"
            "Inside function bodies, `scripts/check_gate_invariant.py`'s "
            "`HELPER_CONSUMERS` gains `scripts/x.py` as a declared consumer of "
            "`scripts/a.py` and `scripts/b.py`.\n"
        )

        pairs = _adr_0005_documented_helper_consumer_pairs(sample_text)

        expected = {
            ("scripts/a.py", "scripts/x.py"),
            ("scripts/b.py", "scripts/x.py"),
        }
        self.assertEqual(expected, pairs)

    def test_protected_paths_skill_regex_matches_harness_integrity_hook(self) -> None:
        """The harness-integrity regex documented in protected-paths SKILL.md
        must match .pre-commit-config.yaml.

        Issue #842 fixed a staleness defect where the SKILL.md-documented
        regex fell out of sync with the configured hook's ``files:``
        pattern (PR #739 added ``pre-coordinator-guard.sh`` to the hook but
        not to SKILL.md). PR #858 resolved that instance but left the
        regex-parity check as optional (issue #842, item 3), so nothing
        guarded against the same drift recurring. This test closes that
        gap by asserting the documented and configured patterns are
        identical.
        """
        skill_path = (
            checker.REPO_ROOT / ".agents" / "skills" / "protected-paths" / "SKILL.md"
        )
        skill_content = skill_path.read_text(encoding="utf-8")

        match = re.search(
            r"\*\*Pre-commit hook:\*\*\s*`harness-integrity`.*?matching\s*`(?P<pattern>[^`]+)`",
            skill_content,
            re.DOTALL,
        )
        self.assertIsNotNone(
            match,
            "Could not extract harness-integrity pattern from "
            ".agents/skills/protected-paths/SKILL.md",
        )
        assert match is not None
        documented_pattern = match.group("pattern")

        config_path = checker.REPO_ROOT / checker.DEFAULT_CONFIG_NAME
        data, error = checker._load_config(config_path)
        self.assertIsNone(
            error, f"Failed to load {checker.DEFAULT_CONFIG_NAME}: {error}"
        )
        self.assertIsNotNone(data)
        assert data is not None

        hook = self._find_hook(data, "harness-integrity", checker.DEFAULT_CONFIG_NAME)

        configured_pattern = hook.get("files", "")
        self.assertEqual(
            documented_pattern,
            configured_pattern,
            "Documented harness-integrity regex in SKILL.md does not match "
            ".pre-commit-config.yaml",
        )

    def test_check_gate_invariant_ci_hook_triggers_on_protected_paths_skill(
        self,
    ) -> None:
        """The CI test-check-gate-invariant hook must trigger on SKILL.md.

        ``test_protected_paths_skill_regex_matches_harness_integrity_hook``
        guards drift between the harness-integrity regex documented in
        ``.agents/skills/protected-paths/SKILL.md`` and the regex configured
        in ``.pre-commit-config.yaml``, but that guard only runs if pre-commit
        actually invokes it. Issue #892 found that the
        ``test-check-gate-invariant`` hook in ``.github/pre-commit-ci.yaml``
        omitted SKILL.md from its ``files:`` trigger, so a PR editing only
        SKILL.md skipped the hook ("no files to check") and the invariant
        test never ran in CI. This asserts the trigger covers SKILL.md
        directly, so a future edit that drops it fails here.

        Following the ``test_harness_integrity_hook_triggers_on_taxonomy``
        pattern (issue #825), checking ``files:`` alone leaves a silent
        failure mode: we also verify that hook-level and top-level
        ``exclude:`` and any ``types:``/``types_or:``/``exclude_types:``
        filters do not exclude the target path, via the shared
        ``_assert_hook_fires`` helper (issue #921).
        """
        ci_config_path = checker.REPO_ROOT / ".github" / "pre-commit-ci.yaml"
        data, error = checker._load_config(ci_config_path)
        self.assertIsNone(error, f"Failed to load {ci_config_path}: {error}")
        self.assertIsNotNone(data)
        assert data is not None

        target_path = ".agents/skills/protected-paths/SKILL.md"
        target_full_path = checker.REPO_ROOT / target_path
        target_tags: set[str] = {"file", "non-executable", "text", "markdown"}
        if identify is not None and target_full_path.exists():
            target_tags = identify.tags_from_path(str(target_full_path))

        hook = self._find_hook(
            data, "test-check-gate-invariant", ".github/pre-commit-ci.yaml"
        )

        self._assert_hook_fires(
            hook,
            data,
            Path(".github") / "pre-commit-ci.yaml",
            target_path,
            target_tags,
            hook_id="test-check-gate-invariant",
        )


if __name__ == "__main__":
    unittest.main()
