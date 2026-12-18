#!/usr/bin/env python3
"""Validate a pre-commit gate configuration against the ADR-0005 invariant.

Used by the ``gate-rehearsal`` CI job. ``.pre-commit-config.yaml`` is the
gate configuration: it must run in the sandbox without VCS access. Each
violation prints one ``ERROR:`` diagnostic to stderr, naming the
offending hook id (or the repository entry) and the fix. A passing run
prints one ``GATE INVARIANT PASSED`` line to stdout naming the number of
hooks checked.

Rules (ADR-0005):

* The file exists, is a YAML mapping with a ``repos`` list, and
  defines at least one hook: an empty gate protects nothing.
* Every ``repos`` entry is ``repo: local``. A hook that needs a VCS
  clone, the Go toolchain, or a default-branch ref belongs in
  ``.github/pre-commit-ci.yaml`` instead.
* Every hook sets an ``id`` and a ``language``.
* A hook ``stages`` list and the top-level ``default_stages`` list,
  when present, contain the ``pre-commit`` stage: pre-commit silently
  omits a hook outside the run stage, so the rehearsal would pass
  while the hook never runs.
* ``language: python`` hooks set ``additional_dependencies`` to a
  non-empty list of exact ``name==version`` pins.
* ``language: system`` hooks run ``python3`` with one script under
  ``scripts/`` and plain arguments only: no shell control operators,
  and the resolved script path stays inside ``scripts/``. Every import
  in the entry script, at any nesting depth, must be a standard-library
  module or resolve to a repository file. Imports resolve the way
  Python resolves them: a bare import searches the base of the file
  being scanned -- the entry script's directory for the entry script,
  and the directory its package was imported from for a reached
  module -- falling back to the entry script's own directory when
  that base does not resolve it, because the interpreter sets
  ``sys.path[0]`` once, to the entry script's directory, for the life
  of the process, so a reached module's bare import can still resolve
  there the way it would at runtime; no other implicit fallback
  applies. ``scripts.``-prefixed imports resolve from the repository
  root; a package ``__init__.py`` wins over a same-named module file;
  namespace directories are allowed along a path whose leaf module
  file exists; a ``from`` import of a name that the package
  initializer binds is an attribute, not a submodule; and relative
  imports resolve from the qualified package name of the importing
  file, then load with the same package-initializer, name, and
  namespace-package handling as an absolute ``from`` import, failing
  closed when they go above the top-level package or resolve to no
  file. Repository files are inspected transitively for every
  import, at any nesting depth, the same way the entry script is:
  class, function, and method bodies all count, because a deferred
  import is not invisible to the gate merely because it runs later
  than module import time. A ``try`` handler does not excuse a
  third-party import: a handler that only swallows ``ImportError``,
  ``Exception``, or every exception (a bare ``except``) is not a
  working fallback, so a guarded import is a violation like any
  other (ADR-0005 item 1). A non-standard-library, non-repository
  import inside a reached repository file is permitted only when the
  file's path and the import's root module name are registered in
  ``ALLOWED_DEFERRED_IMPORTS`` (``scripts/lint.py`` and
  ``scripts/check_gate_invariant.py`` each permit ``yaml`` for the deferred
  PyYAML import in their own ``_load_config``;
  ``scripts/test_check_agents_governance.py`` permits ``yaml`` for the deferred
  PyYAML import in its own ``_get_agents_governance_hook``); any other such
  import is a violation (ADR-0005 item 1).
* Every ``scripts/check_NAME.py`` gate checker has a companion hook
  that runs ``scripts/test_check_NAME.py``, so its negative fixtures
  run in the rehearsal. That companion hook's own ``id`` follows the
  ``test-<subject>`` naming convention derived from the checker's own
  name (``scripts/check_markdown_line_length.py`` expects
  ``test-markdown-line-length``), not an uncanonical outlier such as
  ``test-check-markdown-line-length``.
* A hook whose entry script globs a directory under ``scripts/`` must
  select every file the glob matches, through ``always_run: true`` or
  through ``files:`` and the top-level ``files:`` without a hook-level
  or top-level ``exclude:`` match. ``scripts/test_lint.py`` scans
  ``scripts/*.py`` to prove a repository-wide property, so a
  hand-maintained list of script names would silently skip that proof
  for an omitted script (issue #687). Detection covers ``Path.glob``
  and ``Path.rglob`` calls with a constant pattern, passed positionally
  or as the ``pattern=`` keyword, and a ``case_sensitive`` keyword
  whose constant boolean value is honored when resolving matched files
  rather than discarded (issue #751). It also covers ``glob.glob`` and
  ``glob.iglob`` calls with a constant pattern passed positionally
  only: unlike ``Path.glob``/``rglob``, those functions take a
  ``pathname`` parameter, not ``pattern``, so a ``pattern=`` keyword
  there raises ``TypeError`` rather than being accepted. A computed
  pattern, an unrecognized keyword, and the ``types:`` filters, are not
  evaluated.
* A hook running a ``scripts/test_*.py`` module with a hook-level
  ``files:`` regex must not list a ``scripts/*.py`` file the entry
  script neither imports nor exercises (issue #731, Rule 2 from
  issue #687). A listed script is related when the entry script
  imports it (directly or transitively), when a directory scan in the
  entry script requires it (the rule above), when it is declared in the
  entry module's ``COVERS`` tuple, or when it belongs to a shared
  helper cluster the entry script reaches (``HELPER_CONSUMERS``); a
  required script's companion test script is related alongside it.
  Candidate checks inspect top-level ``scripts/*.py`` files. A hook
  with no hook-level ``files:`` key, or with ``always_run: true``, is
  exempt: neither names a specific script at the hook level.
* Every top-level ``scripts/test_*.py`` file runs from a hook entry in
  ``.pre-commit-config.yaml`` or ``.github/pre-commit-ci.yaml``, or is
  named in ``ALLOWED_UNREGISTERED_TEST_SCRIPTS`` (issue #958). A
  checker's own companion test is already covered by the companion-hook
  rule above; this rule catches a standalone test suite with no checker
  to pair against, which can otherwise be committed without ever being
  wired to a hook in either configuration. Only a hook under a
  ``repo: local`` entry registers a script: a hook from any other
  ``repo:`` runs from a VCS clone, not this repository's ``scripts/``
  (issue #1019); this includes ``repo: meta``, whose built-in hooks run
  bundled with pre-commit itself without cloning anything but are not
  ``repo: local`` either, so they cannot register a script here. The
  hook must also run in the ``pre-commit`` stage, resolved the way
  pre-commit resolves it: the hook's own non-empty ``stages`` list,
  else the top-level ``default_stages`` list when that key is set,
  else every stage. pre-commit itself maps a legacy stage alias
  (``commit``, ``merge-commit``, ``push``) to its current name
  (``pre-commit``, ``pre-merge-commit``, ``pre-push``) before this
  resolution runs; this script performs no such mapping, so a hook
  whose ``stages`` list names only the legacy ``commit`` alias is
  flagged here even though pre-commit still runs it in the gate stage.
  An empty ``stages: []`` list falls back like a missing one, so it
  registers a script whenever the inherited stages include
  ``pre-commit`` (issue #1063); the ``stages`` rule above
  still rejects that empty list in the gate configuration. A sibling
  configuration that exists but fails to load produces its own
  diagnostic instead of being skipped, so the scripts it registers do
  not surface only as "has no gate hook" diagnostics (issue #1019).
* In every top-level ``scripts/test_*.py`` file, a top-level
  ``if __name__ == "__main__":`` guard that invokes ``unittest.main()``
  is the module's final statement: no ``ast.ClassDef``,
  ``ast.FunctionDef``, or ``ast.AsyncFunctionDef`` follows it, directly
  or within compound blocks (issue #1053). The gate runs each such file
  as a direct interpreter invocation, not through pytest discovery, so
  ``unittest.main()`` calls ``sys.exit()`` before the interpreter ever
  reaches a definition placed after the guard; that definition silently
  never runs, the way four ``TestCase`` subclasses added by PR #1025 did
  not.

PyYAML is used because this script runs only in CI, where the rehearsal
environment installs it; the script is not itself a gate hook.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import os
import posixpath
import re
import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_NAME = ".pre-commit-config.yaml"
CI_CONFIG_RELATIVE = ".github/pre-commit-ci.yaml"
ALLOWED_LANGUAGES = ("python", "pygrep", "system")
ENTRY_EXAMPLE = 'for example "python3 scripts/check_foo.py --flag"'
MAX_SUBJECT_CHARS = 80
GATE_STAGE = "pre-commit"
ENTRY_INTERPRETERS = ("python", "python3")
PATH_CHAIN_METHODS = ("resolve", "absolute")
SCAN_REQUESTERS = ("glob", "rglob")
MODULE_GLOB_FUNCTIONS = ("glob", "iglob")
GLOB_METHOD_SUPPORTED_KEYWORDS = ("case_sensitive",)
SCRIPTS_DIRECTORY = "scripts"
EXACT_PIN_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+==[A-Za-z0-9_.+-]+$")
THIRD_PARTY_FIX = (
    'convert the hook to language "python" with pinned '
    "additional_dependencies, or move it to .github/pre-commit-ci.yaml"
)
# shortcut: one character per operator class covers chaining, piping,
# redirection, substitution, and expansion; upgrade to a shell tokenizer
# if an entry ever needs a quoted operator character.
SHELL_METACHARACTERS = frozenset("&|;><`$\n\r")
# ADR-0005 Rule 2 (issue #731, following #687/#690): a shared helper reached
# only through a function-scoped import -- guarded, per ADR-0005, because the
# helper resolves differently when the module is reached as ``scripts.<name>``
# rather than run directly -- is grouped into an explicit cluster here rather
# than relying solely on `_scan_entry_imports`'s recursive, all-nesting-depth
# import scan to discover it. Each entry names one such helper's
# repository-relative path and the scripts that import it this way. A test hook
# whose scan reaches any member of a cluster may legitimately trigger on every
# other member. Keep this allowlist small; document additions in the ADR-0005
# amendment.
HELPER_CONSUMERS: dict[str, frozenset[str]] = {
    "scripts/ci.py": frozenset(
        {
            "scripts/check_harness_integrity.py",
            "scripts/lint.py",
            "scripts/check_spec_validator.py",
        }
    ),
    "scripts/git_base.py": frozenset(
        {
            "scripts/check_adr_amendments.py",
            "scripts/check_spec_validator.py",
            "scripts/check_baseline_ratchet.py",
        }
    ),
    "scripts/markdown_fence.py": frozenset(
        {
            "scripts/check_validator_spec_parity.py",
            "scripts/check_markdown_atx_headings.py",
            "scripts/check_markdown_line_length.py",
            "scripts/check_markdown_emphasis_style.py",
            "scripts/check_markdown_links.py",
            "scripts/check_markdown_ol_prefix.py",
        }
    ),
    "scripts/markdown_scan.py": frozenset(
        {
            "scripts/check_markdown_atx_headings.py",
            "scripts/check_markdown_line_length.py",
            "scripts/check_markdown_emphasis_style.py",
            "scripts/check_markdown_links.py",
            "scripts/check_markdown_ol_prefix.py",
        }
    ),
    "scripts/frontmatter.py": frozenset(
        {
            "scripts/check_markdown_line_length.py",
            "scripts/check_markdown_emphasis_style.py",
            "scripts/check_markdown_ol_prefix.py",
        }
    ),
}
# ADR-0005 item 1 amendment (issue #854): a reached repository file's import is
# scanned at every nesting depth, including function and method bodies, so a
# deferred (function- or method-scope) import is no longer invisible to the
# scan the way a module-scope-only scan would miss it. Each entry names one
# reached file's repository-relative path and the non-standard-library module
# names it is vetted to import lazily, in a function or method body:
# ``scripts/lint.py``'s ``_load_config`` and
# ``scripts/check_gate_invariant.py``'s own ``_load_config`` (issue #873) both
# defer their PyYAML import this way, so neither executes unconditionally at
# module import time. ``scripts/test_check_agents_governance.py``'s
# ``_get_agents_governance_hook`` (issue #845) defers its PyYAML import the
# same way, to parse the ``agents-governance`` hook's own
# ``.pre-commit-config.yaml`` entry instead of navigating it with regular
# expressions. Keep this allowlist small; document additions in the
# ADR-0005 amendment.
ALLOWED_DEFERRED_IMPORTS: dict[str, set[str]] = {
    "scripts/lint.py": {"yaml"},
    "scripts/check_gate_invariant.py": {"yaml"},
    "scripts/test_check_agents_governance.py": {"yaml"},
}
# Issue #958: a standalone scripts/test_*.py suite has no scripts/check_NAME.py
# checker to pair with, so _check_companions never requires a hook for it, and
# it can be committed without ever being wired into either pre-commit
# configuration (scripts/test_coordinator_admission.py went unhooked for
# multiple releases this way). Every top-level scripts/test_*.py file must
# either run from a hook entry in .pre-commit-config.yaml or
# .github/pre-commit-ci.yaml, or be named here with a comment stating what
# already exercises it. Keep this allowlist small and documented.
ALLOWED_UNREGISTERED_TEST_SCRIPTS: frozenset[str] = frozenset()


@dataclass
class GateReport:
    """Result of checking one gate configuration file."""

    config_display: str
    hooks_checked: int
    diagnostics: list[str]


@dataclass(frozen=True)
class ScanFrame:
    """One repository file in the import scan.

    ``file`` is the repo-relative path. ``package`` is the qualified
    package name the file belongs to; ``None`` marks the entry script
    and top-level modules, which have no package. ``base`` is the
    ``sys.path``-style directory that the qualified name resolves from.
    """

    file: str
    package: str | None
    base: str


@dataclass
class ScanState:
    """State carried through one gate-script import scan.

    ``repo_root`` anchors every path. ``visited`` holds repository
    files already inspected, and ``diagnostics`` collects the rendered
    import violations.
    """

    repo_root: Path
    visited: set[str]
    diagnostics: list[str]


def _violation(display: str, subject: str, message: str) -> str:
    """Return one formatted gate-invariant diagnostic line."""
    return f"ERROR: {display}: {subject}: {message}"


def _short(value: object) -> str:
    """Return a bounded string form of *value* for diagnostic output."""
    text = str(value)
    if len(text) <= MAX_SUBJECT_CHARS:
        return text
    return text[: MAX_SUBJECT_CHARS - 3] + "..."


def _display_path(path: Path, repo_root: Path) -> str:
    """Return *path* relative to *repo_root*, or absolute when outside."""
    absolute = Path(os.path.abspath(path))
    try:
        return absolute.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return absolute.as_posix()


def _load_config(path: Path) -> tuple[dict[str, object] | None, str | None]:
    """Return the parsed gate configuration mapping, or an error."""
    import yaml

    try:
        with open(path, encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
    except (OSError, UnicodeError) as error:
        return None, f"cannot read gate configuration ({type(error).__name__})"
    except yaml.YAMLError:
        return None, "gate configuration is not valid YAML"
    if not isinstance(data, dict):
        return None, "gate configuration must be a YAML mapping"
    return data, None


def _check_default_stages(
    data: dict[str, object],
    display: str,
) -> list[str]:
    """Reject a ``default_stages`` list without the gate stage.

    pre-commit silently omits a hook whose stages do not contain the
    run stage, so a configuration-wide default outside the gate stage
    would silence every hook without printing a ``Skipped`` line.
    """
    if "default_stages" not in data:
        return []
    stages = data["default_stages"]
    if isinstance(stages, list) and GATE_STAGE in stages:
        return []
    message = (
        f"default_stages must contain the {GATE_STAGE} stage; the gate "
        f"runs the {GATE_STAGE} stage, and a hook outside it cannot be "
        "rehearsed"
    )
    return [_violation(display, "default_stages", message)]


def _repo_subject(entry: dict[str, object]) -> str:
    """Return the repository value that names a repository-level violation."""
    if "repo" not in entry:
        return "<missing repo>"
    return _short(entry["repo"])


def _hook_subject(hook: object, repo_value: str) -> str:
    """Return the hook id that names a hook-level violation.

    A hook without a usable id is named by its repository entry value.
    """
    if isinstance(hook, dict):
        hook_id = hook.get("id")
        if isinstance(hook_id, str) and hook_id:
            return hook_id
    return repo_value


def _check_repo_entry(
    entry: object,
    display: str,
) -> tuple[list[str], list[tuple[object, str]]]:
    """Return the diagnostics and local hooks for one ``repos`` entry.

    Each local hook is one ``(hook, repo value)`` pair. Entries that are
    not ``repo: local`` contribute no hooks: their hooks come from a VCS
    clone and are not part of the gate.
    """
    if not isinstance(entry, dict):
        diagnostic = _violation(display, _short(entry), "repo entry must be a mapping")
        return [diagnostic], []
    if entry.get("repo") != "local":
        message = (
            'repo must be "local"; convert the hook to a local hook with '
            "pinned additional_dependencies, or move it to "
            ".github/pre-commit-ci.yaml (ADR-0005)"
        )
        return [_violation(display, _repo_subject(entry), message)], []
    hooks = entry.get("hooks")
    if not isinstance(hooks, list):
        diagnostic = _violation(display, "local", "repo entry must define a hooks list")
        return [diagnostic], []
    return [], [(hook, "local") for hook in hooks]


def _check_hook(
    hook: object,
    subject: str,
    display: str,
    repo_root: Path,
) -> list[str]:
    """Return every diagnostic for one hook entry."""
    if not isinstance(hook, dict):
        return [_violation(display, subject, "hook entry must be a mapping")]
    diagnostics: list[str] = []
    hook_id = hook.get("id")
    if not (isinstance(hook_id, str) and hook_id):
        diagnostics.append(_violation(display, subject, 'hook must set an "id"'))
    diagnostics.extend(_check_hook_stages(hook, subject, display))
    language = hook.get("language")
    if not (isinstance(language, str) and language):
        allowed = ", ".join(ALLOWED_LANGUAGES)
        diagnostics.append(
            _violation(
                display, subject, f"hook must set a language (one of: {allowed})"
            )
        )
        return diagnostics
    if language == "python":
        diagnostics.extend(_check_python_hook(hook, subject, display))
    elif language == "system":
        diagnostics.extend(_check_system_hook(hook, subject, display, repo_root))
    elif language != "pygrep":
        allowed = ", ".join(ALLOWED_LANGUAGES)
        diagnostics.append(
            _violation(
                display,
                subject,
                f'language "{language}" is not allowed in the gate '
                f"configuration; allowed languages are: {allowed} (ADR-0005)",
            )
        )
    return diagnostics


def _check_hook_stages(
    hook: dict[str, object],
    subject: str,
    display: str,
) -> list[str]:
    """Reject a ``stages`` list without the gate stage.

    A missing ``stages`` key is allowed: pre-commit then runs the hook
    in the ``pre-commit`` stage by default.
    """
    if "stages" not in hook:
        return []
    stages = hook["stages"]
    if isinstance(stages, list) and GATE_STAGE in stages:
        return []
    message = (
        f"stages must contain the {GATE_STAGE} stage; the gate runs the "
        f"{GATE_STAGE} stage, and a hook outside it cannot be rehearsed"
    )
    return [_violation(display, subject, message)]


def _check_python_hook(
    hook: dict[str, object],
    subject: str,
    display: str,
) -> list[str]:
    """Return diagnostics for one ``language: python`` hook."""
    dependencies = hook.get("additional_dependencies")
    if dependencies is None:
        message = (
            'language "python" hooks must set additional_dependencies to a '
            'non-empty list of "name==version" pins'
        )
        return [_violation(display, subject, message)]
    if not isinstance(dependencies, list) or not dependencies:
        message = (
            'additional_dependencies must be a non-empty list of "name==version" pins'
        )
        return [_violation(display, subject, message)]
    diagnostics: list[str] = []
    for dependency in dependencies:
        if not (isinstance(dependency, str) and _is_exact_pin(dependency)):
            message = (
                f'dependency "{_short(dependency)}" must be an exact '
                f'"name==version" pin (for example "ruff==0.17.5")'
            )
            diagnostics.append(_violation(display, subject, message))
    return diagnostics


def _is_exact_pin(dependency: str) -> bool:
    """Return True when *dependency* has the exact ``name==version`` form.

    Only a plain name and an exact version pin give the sandbox a
    deterministic install; URLs, ``git+`` references, ``@``, ``#``,
    extras, and environment markers are rejected.
    """
    return EXACT_PIN_PATTERN.fullmatch(dependency) is not None


def _contains_shell_metacharacters(tokens: list[str]) -> bool:
    """Return True when any entry token holds a shell control operator.

    ``&``, ``|``, ``;``, ``>``, ``<``, the backtick, and ``$`` cover
    chained commands, pipelines, redirections, and substitutions.
    Newline and carriage return separate commands in a shell.
    """
    return any(SHELL_METACHARACTERS.intersection(token) for token in tokens)


def _parse_entry_script(
    entry: str,
    interpreters: tuple[str, ...] = ("python3",),
) -> str | None:
    """Return the ``scripts/`` path that one entry runs, or None.

    *interpreters* limits the accepted command names. System hooks run
    ``python3`` only; the file-trigger invariant also accepts ``python``
    because a ``language: python`` hook may run the same script.
    """
    try:
        tokens = shlex.split(entry)
    except ValueError:
        return None
    if len(tokens) < 2 or tokens[0] not in interpreters:
        return None
    if _contains_shell_metacharacters(tokens):
        return None
    script = Path(tokens[1]).as_posix()
    if not (script.startswith("scripts/") and script.endswith(".py")):
        return None
    return script


def _check_system_hook(
    hook: dict[str, object],
    subject: str,
    display: str,
    repo_root: Path,
) -> list[str]:
    """Return diagnostics for one ``language: system`` hook."""
    entry = hook.get("entry")
    if not isinstance(entry, str) or not entry:
        message = (
            "system hooks must run a python3 script under scripts/ with "
            f"plain arguments only ({ENTRY_EXAMPLE})"
        )
        return [_violation(display, subject, message)]
    script = _parse_entry_script(entry)
    if script is None:
        message = (
            f'system entry "{_short(entry)}" must run a python3 script '
            f"under scripts/ with plain arguments only ({ENTRY_EXAMPLE})"
        )
        return [_violation(display, subject, message)]
    return _check_entry_script(script, subject, display, repo_root)


def _is_inside_scripts(path: Path, repo_root: Path) -> bool:
    """Return True when *path* resolves inside the ``scripts/`` directory."""
    scripts_directory = (repo_root / "scripts").resolve()
    try:
        path.resolve().relative_to(scripts_directory)
    except (OSError, ValueError):
        return False
    return True


def _check_entry_script(
    script: str,
    subject: str,
    display: str,
    repo_root: Path,
) -> list[str]:
    """Return diagnostics for the script that one system entry runs."""
    path = repo_root / script
    if not _is_inside_scripts(path, repo_root):
        message = f'entry script "{script}" escapes the scripts/ directory'
        return [_violation(display, subject, message)]
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        message = f'cannot read entry script "{script}" ({type(error).__name__})'
        return [_violation(display, subject, message)]
    try:
        tree = ast.parse(source)
    except SyntaxError:
        message = f'entry script "{script}" does not parse as Python'
        return [_violation(display, subject, message)]
    return [
        _violation(display, subject, diagnostic)
        for diagnostic in _import_diagnostics(script, tree, repo_root)
    ]


def _scan_entry_imports(script: str, tree: ast.Module, repo_root: Path) -> ScanState:
    """Scan every import reachable from *script* and return the scan state.

    The entry script is inspected at any nesting depth, so imports
    nested in functions count. Repository files that any import loads
    are parsed and inspected for their imports at every nesting depth
    with the same rules. ``state.visited`` holds the entry script and every
    repository file an import reaches, so each file is inspected once
    and the recursion stays bounded; the trigger-precision check
    (issue #731) reuses this set to find a test hook's dependencies
    without re-running the scan.
    """
    entry = ScanFrame(
        file=script,
        package=None,
        base=_parent_directory(script),
    )
    state = ScanState(repo_root=repo_root, visited={script}, diagnostics=[])
    _scan_imports(_all_imports(tree), (entry,), state)
    return state


def _import_diagnostics(script: str, tree: ast.Module, repo_root: Path) -> list[str]:
    """Return every import violation reachable from *script*."""
    return _scan_entry_imports(script, tree, repo_root).diagnostics


def _scan_imports(
    imports: list[ast.Import | ast.ImportFrom],
    chain: tuple[ScanFrame, ...],
    state: ScanState,
) -> None:
    """Inspect *imports* and every repository file they load."""
    for node in imports:
        if isinstance(node, ast.Import):
            for alias in node.names:
                _scan_dotted_import(alias.name, chain, state)
        elif isinstance(node, ast.ImportFrom):
            _scan_from_import(node, chain, state)


def _is_allowed_deferred_import(root: str, chain: tuple[ScanFrame, ...]) -> bool:
    """Return True when *root* is a vetted deferred import of the current file.

    The current file is the last frame of *chain*: the file whose
    import statement is being resolved. ``ALLOWED_DEFERRED_IMPORTS``
    names, per file, the non-standard-library module names that file
    is vetted to import lazily (ADR-0005 item 1 amendment, issue
    #854): since a reached file's function and method bodies are
    scanned the same way its module scope is, an unregistered
    deferred import is a violation like any other.
    """
    return root in ALLOWED_DEFERRED_IMPORTS.get(chain[-1].file, set())


def _resolve_bare_import(
    resolve: Callable[[str], list[str]],
    base: str,
    chain: tuple[ScanFrame, ...],
) -> tuple[list[str], str]:
    """Return the files *resolve* finds for *base*, with the base used.

    *resolve* resolves a bare module name against one base directory.
    When *base* (the current file's own base, the last frame of
    *chain*) finds nothing, retry against the entry script's base (the
    first frame of *chain*): the interpreter sets ``sys.path[0]`` once,
    to the entry script's own directory, for the life of the process,
    so a reached file's bare import can still resolve there the way it
    would at runtime, even when the file's own base (computed from how
    an importer reached it) does not satisfy it.
    """
    files = resolve(base)
    entry_base = chain[0].base
    if files or base == entry_base:
        return files, base
    entry_files = resolve(entry_base)
    return (entry_files, entry_base) if entry_files else (files, base)


def _scan_dotted_import(
    dotted: str,
    chain: tuple[ScanFrame, ...],
    state: ScanState,
) -> None:
    """Inspect one dotted module name of an ``import`` statement.

    A bare name searches the base of the file being scanned (the last
    frame of *chain*), falling back to the entry script's base
    (``_resolve_bare_import``): Python searches ``sys.path``, never a
    sibling directory. ``scripts.``-prefixed names resolve from the
    repository root. A name that resolves nowhere and whose root is
    not standard library is a third-party import, unless the
    importing file is vetted for it (``ALLOWED_DEFERRED_IMPORTS``).
    """
    if dotted == "scripts" or dotted.startswith("scripts."):
        files = _module_files_in_base("", dotted, state.repo_root)
        _scan_file_list(files, "", chain, state)
        return
    root = dotted.split(".")[0]
    files, base = _resolve_bare_import(
        lambda base: _module_files_in_base(base, dotted, state.repo_root),
        chain[-1].base,
        chain,
    )
    if files:
        _scan_file_list(files, base, chain, state)
        return
    if root not in sys.stdlib_module_names and not _is_allowed_deferred_import(
        root, chain
    ):
        problem = _third_party_detail(root)
        state.diagnostics.append(_import_diagnostic(chain, problem, THIRD_PARTY_FIX))


def _scan_from_import(
    node: ast.ImportFrom,
    chain: tuple[ScanFrame, ...],
    state: ScanState,
) -> None:
    """Inspect one ``from`` import statement."""
    if node.level > 0:
        _scan_relative_import(node, chain, state)
        return
    module = node.module or ""
    root = module.split(".")[0]
    if root == "scripts":
        base = ""
        files = _from_import_files(node, module, base, state.repo_root)
    else:
        files, base = _resolve_bare_import(
            lambda base: _from_import_files(node, module, base, state.repo_root),
            chain[-1].base,
            chain,
        )
    if files:
        _scan_file_list(files, base, chain, state)
        return
    if root not in sys.stdlib_module_names and not _is_allowed_deferred_import(
        root, chain
    ):
        problem = _third_party_detail(root)
        state.diagnostics.append(_import_diagnostic(chain, problem, THIRD_PARTY_FIX))


def _scan_relative_import(
    node: ast.ImportFrom,
    chain: tuple[ScanFrame, ...],
    state: ScanState,
) -> None:
    """Inspect one relative ``from`` import statement.

    The import resolves from the qualified package of the file being
    scanned (the last frame of *chain*), one package up per dot beyond
    the first: ``from .child import bad`` targets ``package.child``,
    and ``from . import helper`` targets the package itself. The
    target then loads with the same package-initializer, name, and
    namespace-package handling as an absolute ``from`` import.
    Traversal above the top-level package, or a target that resolves
    to no repository file, fails closed.
    """
    frame = chain[-1]
    package = _relative_package(node.level, frame.package)
    if package is None:
        problem = (
            f'uses relative import "{_relative_render(node)}" that goes above '
            "the top-level package"
        )
        state.diagnostics.append(_import_diagnostic(chain, problem, "fix the import"))
        return
    module = f"{package}.{node.module}" if node.module else package
    files = _from_import_files(node, module, frame.base, state.repo_root)
    unresolved = _unresolved_relative_targets(
        node, module, files, frame.base, state.repo_root
    )
    for qualified in unresolved:
        problem = (
            f'uses relative import "{_relative_render(node)}" that resolves '
            f'to no repository file for "{qualified}"'
        )
        state.diagnostics.append(
            _import_diagnostic(chain, problem, "fix the import or add the module")
        )
    if files:
        _scan_file_list(files, frame.base, chain, state)


def _relative_package(level: int, package: str | None) -> str | None:
    """Return the package that a relative import resolves from.

    ``None`` means the file has no package (the entry script or a
    top-level module), or the import goes above the top-level package.
    """
    if package is None:
        return None
    parts = package.split(".")
    if level - 1 >= len(parts):
        return None
    return ".".join(parts[: len(parts) - (level - 1)])


def _unresolved_relative_targets(
    node: ast.ImportFrom,
    module: str,
    files: list[str],
    base: str,
    repo_root: Path,
) -> list[str]:
    """Return the qualified targets of one relative import with no file.

    *module* is the qualified target module. A named module target
    (``from .child import bad``) is unresolved when no repository file
    loaded at or below its own stem. A package-level name target
    (``from . import helper``) is unresolved when the package
    initializer does not bind the name and no submodule file loaded
    for it.
    """
    stem = _module_stem(base, module)
    if node.module:
        return [] if _stem_loaded(stem, files) else [module]
    initializer = _parse_repository_module(f"{stem}/__init__.py", repo_root)
    unresolved: list[str] = []
    for alias in node.names:
        if initializer is not None and _binds_name(initializer, alias.name):
            continue
        if _stem_loaded(f"{stem}/{alias.name}", files):
            continue
        unresolved.append(f"{module}.{alias.name}")
    return unresolved


def _module_stem(base: str, module: str) -> str:
    """Return the repository path stem of one qualified module in *base*."""
    return "/".join(([base] if base else []) + module.split("."))


def _stem_loaded(stem: str, files: list[str]) -> bool:
    """Return True when one of *files* loaded at or below *stem*.

    A module stem loads through its module file, its package
    initializer, or a submodule file below it. Ancestor package
    initializers alone do not count.
    """
    return any(
        loaded == f"{stem}.py"
        or loaded == f"{stem}/__init__.py"
        or loaded.startswith(f"{stem}/")
        for loaded in files
    )


def _relative_render(node: ast.ImportFrom) -> str:
    """Return the written form of one relative import, ``"..pkg"``."""
    return f"{'.' * node.level}{node.module or ''}"


def _scan_file_list(
    files: list[str],
    base: str,
    chain: tuple[ScanFrame, ...],
    state: ScanState,
) -> None:
    """Inspect every repository file in *files*, extending the chain.

    A file already in the chain is skipped: it was inspected where the
    chain first reached it.
    """
    chained = {frame.file for frame in chain}
    current = chain
    for module_file in files:
        if module_file in chained:
            continue
        chained.add(module_file)
        frame = _scan_frame(module_file, base)
        current = _scan_repository_file(frame, current, state)


def _scan_frame(module_file: str, base: str) -> ScanFrame:
    """Return the scan frame for one resolved repository file.

    The qualified module name comes from the path relative to *base*.
    A package ``__init__.py`` belongs to its own package; a plain
    module belongs to its parent package.
    """
    relative = module_file[len(base) + 1 :] if base else module_file
    if relative.endswith("/__init__.py"):
        package = relative[: -len("/__init__.py")].replace("/", ".")
    else:
        parts = relative[: -len(".py")].split("/")
        package = ".".join(parts[:-1]) if len(parts) > 1 else None
    return ScanFrame(file=module_file, package=package, base=base)


def _scan_repository_file(
    frame: ScanFrame,
    chain: tuple[ScanFrame, ...],
    state: ScanState,
) -> tuple[ScanFrame, ...]:
    """Parse one repository file and return the chain extended with it.

    An already-visited file is not parsed again, but it still extends
    the chain, so a submodule diagnostic names the package files that
    import it. Every import in the file is scanned, at any nesting
    depth, the same way the entry script is scanned (ADR-0005 item 1
    amendment, issue #854): a deferred import inside a function or
    method body is not invisible merely because it runs later than
    module import time.

    A file this scan reaches that cannot be read or parsed stops the
    scan from seeing any import the file makes, which could otherwise
    hide a disallowed import behind a corrupt or non-UTF-8 file
    (issue #855); report a violation instead of silently treating the
    file as import-free.
    """
    extended = (*chain, frame)
    if frame.file in state.visited:
        return extended
    state.visited.add(frame.file)
    tree, error = _parse_repository_module_for_scan(frame.file, state.repo_root)
    if tree is not None:
        _scan_imports(_all_imports(tree), extended, state)
    elif error is not None:
        problem = f'reaches "{frame.file}" which cannot be read or parsed ({error})'
        state.diagnostics.append(
            _import_diagnostic(
                chain,
                problem,
                "fix or remove the unreadable file so its imports can be verified",
            )
        )
    return extended


def _parse_repository_module(module_path: str, repo_root: Path) -> ast.Module | None:
    """Return the parsed repository module, or None when unreadable."""
    try:
        source = (repo_root / module_path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _parse_repository_module_for_scan(
    module_path: str, repo_root: Path
) -> tuple[ast.Module | None, str | None]:
    """Return ``(tree, error)`` for the import scan's reachability check.

    Unlike ``_parse_repository_module``, the error reason is returned
    alongside ``None`` so ``_scan_repository_file`` can report a gate
    invariant violation instead of silently stopping the scan.
    """
    try:
        source = (repo_root / module_path).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        return None, type(error).__name__
    try:
        return ast.parse(source), None
    except SyntaxError as error:
        return None, type(error).__name__


def _module_files_in_base(base: str, dotted: str, repo_root: Path) -> list[str]:
    """Return the files that *dotted* loads when resolved inside *base*.

    An empty *base* resolves from the repository root (the
    ``scripts.`` import form), so the base directory's own
    ``__init__.py`` counts as an ancestor package. A non-empty *base*
    is a ``sys.path`` entry, so resolution starts inside it. The
    ``__init__.py`` of every ancestor package comes first, then the
    leaf; a namespace directory (no ``__init__.py``) contributes no
    file but does not stop the resolution.
    """
    base_parts = base.split("/") if base else []
    components = base_parts + dotted.split(".")
    files: list[str] = []
    for depth in range(len(base_parts) + 1, len(components)):
        candidate = f"{'/'.join(components[:depth])}/__init__.py"
        if (repo_root / candidate).is_file():
            files.append(candidate)
    files.extend(_leaf_module_files(components, repo_root))
    return files


def _leaf_module_files(components: list[str], repo_root: Path) -> list[str]:
    """Return the leaf package or module file for the full components.

    A package ``__init__.py`` wins over a same-named module file, the
    way Python's finder prefers a package.
    """
    stem = "/".join(components)
    package = f"{stem}/__init__.py"
    if (repo_root / package).is_file():
        return [package]
    module = f"{stem}.py"
    if (repo_root / module).is_file():
        return [module]
    return []


def _from_import_files(
    node: ast.ImportFrom,
    module: str,
    base: str,
    repo_root: Path,
) -> list[str]:
    """Return the files that ``from module import names`` loads in *base*.

    The module's own files come first. Each imported name then adds its
    submodule file, unless the module is a plain file or its package
    initializer binds the name as an attribute. A module with no file
    of its own is a namespace package: its names resolve as submodules.
    """
    files = _module_files_in_base(base, module, repo_root)
    if not files:
        return _submodule_files(node, module, base, repo_root, None)
    leaf = files[-1]
    if not leaf.endswith("/__init__.py"):
        return files
    tree = _parse_repository_module(leaf, repo_root)
    return _dedupe(files + _submodule_files(node, module, base, repo_root, tree))


def _submodule_files(
    node: ast.ImportFrom,
    module: str,
    base: str,
    repo_root: Path,
    bound: ast.Module | None,
) -> list[str]:
    """Return the submodule files for the names of one ``from`` import.

    *bound* is the parsed package initializer: a name it binds is an
    attribute, not a submodule. ``None`` means no initializer exists,
    so every name resolves as a submodule.
    """
    files: list[str] = []
    for alias in node.names:
        if bound is not None and _binds_name(bound, alias.name):
            continue
        files.extend(_module_files_in_base(base, f"{module}.{alias.name}", repo_root))
    return files


def _binds_name(tree: ast.Module, name: str) -> bool:
    """Return True when the module body unconditionally binds *name*."""
    return any(_statement_binds(statement, name) for statement in tree.body)


def _statement_binds(statement: ast.stmt, name: str) -> bool:
    """Return True when one top-level statement binds *name*.

    Assignments, annotated assignments with a value, function and class
    definitions, and import aliases bind names. Statements inside
    conditional blocks do not count: they are not unconditional.
    """
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return statement.name == name
    if isinstance(statement, ast.Assign):
        return _assign_binds(statement, name)
    if isinstance(statement, ast.AnnAssign):
        return _annotation_binds(statement, name)
    if isinstance(statement, ast.Import):
        return any(_import_binds(alias, name) for alias in statement.names)
    if isinstance(statement, ast.ImportFrom):
        return any((alias.asname or alias.name) == name for alias in statement.names)
    return False


def _assign_binds(statement: ast.Assign, name: str) -> bool:
    """Return True when one assignment binds *name*."""
    return any(
        isinstance(target, ast.Name) and target.id == name
        for target in statement.targets
    )


def _annotation_binds(statement: ast.AnnAssign, name: str) -> bool:
    """Return True when one annotated assignment binds *name*.

    An annotation without a value ("child: int") binds no name: Python
    records it in ``__annotations__`` only, so ``from pkg import
    child`` still loads the ``pkg.child`` submodule.
    """
    if statement.value is None:
        return False
    return isinstance(statement.target, ast.Name) and statement.target.id == name


def _import_binds(alias: ast.alias, name: str) -> bool:
    """Return True when one ``import`` alias binds *name*.

    ``import pkg.child`` binds ``pkg``, not ``child``; an ``as`` name
    always wins.
    """
    if alias.asname:
        return alias.asname == name
    return alias.name.split(".")[0] == name


def _parent_directory(path: str) -> str:
    """Return the directory part of one repo-relative POSIX path."""
    return path.rsplit("/", 1)[0] if "/" in path else ""


def _dedupe(files: list[str]) -> list[str]:
    """Return *files* without duplicates, keeping the first order."""
    return list(dict.fromkeys(files))


def _all_imports(tree: ast.Module) -> list[ast.Import | ast.ImportFrom]:
    """Return every import in *tree*, at any nesting depth."""
    collector = _ImportCollector()
    collector.visit(tree)
    return collector.imports


class _ImportCollector(ast.NodeVisitor):
    """Collect each import node in a module, at any nesting depth.

    Module-level ``if``, ``try``, and loop blocks, class bodies, and
    function and async function bodies (including methods) are all
    descended into: a deferred import is not invisible merely because
    it runs only when the function is called, rather than at module
    import time (ADR-0005 item 1 amendment, issue #854). ``try``
    statement bodies, handlers, ``else`` bodies, and ``finally``
    bodies are collected like any other block: a handler that only
    swallows ``ImportError`` is not a working fallback, so it does not
    make an import optional.
    """

    def __init__(self) -> None:
        self.imports: list[ast.Import | ast.ImportFrom] = []

    def visit_Import(self, node: ast.Import) -> None:
        """Record one ``import`` statement."""
        self.imports.append(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """Record one ``from`` import statement."""
        self.imports.append(node)


def _import_diagnostic(
    chain: tuple[ScanFrame, ...],
    problem: str,
    fix: str,
) -> str:
    """Return one rendered import diagnostic with its file chain."""
    through = ""
    if len(chain) > 1:
        links = " -> ".join(f'"{frame.file}"' for frame in chain[1:])
        through = f" through {links}"
    return f'entry script "{chain[0].file}" {problem}{through}; {fix}'


def _third_party_detail(module: str) -> str:
    """Return the problem text for one third-party import."""
    return f'imports "{module}" outside the standard library and the repository'


def _system_script(hook: object) -> str | None:
    """Return the ``scripts/`` path a system hook entry runs, or None."""
    if not isinstance(hook, dict) or hook.get("language") != "system":
        return None
    entry = hook.get("entry")
    if not isinstance(entry, str):
        return None
    return _parse_entry_script(entry)


def _is_checker_script(script: str) -> bool:
    """Return True when *script* names a ``scripts/check_NAME.py`` checker.

    Companion detection only runs on scripts that already parse as
    ``scripts/*.py`` system entries.
    """
    return script.rsplit("/", 1)[-1].startswith("check_")


def _companion_test_script(script: str) -> str:
    """Return the test script required beside one gate checker script."""
    directory, _, name = script.rpartition("/")
    return f"{directory}/test_{name}"


def _companion_hook_id(script: str) -> str:
    """Return the expected companion hook id for a gate checker script.

    ADR-0005 names the companion hook by dropping the checker's
    ``check_`` prefix and replacing underscores with hyphens, so
    ``scripts/check_markdown_line_length.py`` expects
    ``test-markdown-line-length``, not the uncanonical
    ``test-check-markdown-line-length``.
    """
    name = script.rsplit("/", 1)[-1]
    subject = name.removeprefix("check_").removesuffix(".py").replace("_", "-")
    return f"test-{subject}"


def _check_companions(
    checkers: list[tuple[str, str]],
    entry_scripts: set[str],
    entry_script_ids: dict[str, str],
    display: str,
) -> list[str]:
    """Require a companion test hook for every gate checker script.

    Beyond presence, the companion hook's own ``id`` must follow the
    ``test-<subject>`` naming convention (ADR-0005): an uncanonical id
    such as ``test-check-widget`` is a structural naming defect that
    code review alone has previously missed (issue #899, #924).
    """
    diagnostics: list[str] = []
    for subject, script in checkers:
        test_script = _companion_test_script(script)
        if test_script not in entry_scripts:
            message = (
                f'gate checker "{script}" has no companion test hook; add a '
                f'system hook running "{test_script}" so its negative '
                "fixtures run in the rehearsal (ADR-0005)"
            )
            diagnostics.append(_violation(display, subject, message))
            continue
        expected_id = _companion_hook_id(script)
        actual_id = entry_script_ids.get(test_script)
        if actual_id is not None and actual_id != expected_id:
            message = (
                f'gate checker "{script}" companion test hook has id '
                f'"{actual_id}", expected "{expected_id}"'
            )
            diagnostics.append(_violation(display, subject, message))
    return diagnostics


def _hook_entry_script(hook: object) -> str | None:
    """Return the ``scripts/`` path a hook's entry runs, or None.

    Unlike ``_system_script``, this accepts a ``language: python`` hook
    that runs the script with ``python``, because the file-trigger
    invariant applies to every hook whose entry runs a repository
    script.
    """
    if not isinstance(hook, dict):
        return None
    entry = hook.get("entry")
    if not isinstance(entry, str):
        return None
    return _parse_entry_script(entry, ENTRY_INTERPRETERS)


def _registration_entry_script(
    entry: str,
    interpreters: tuple[str, ...] = ENTRY_INTERPRETERS,
) -> str | None:
    """Return the ``scripts/`` path *entry* runs, tolerating interpreter flags.

    Unlike ``_parse_entry_script``, a flag token (such as ``-B`` in
    ``python -B scripts/test_check_harness_integrity.py``) between the
    interpreter and the script does not disqualify the entry: a
    ``language: python`` hook may pass interpreter flags, while the
    structural ``language: system`` rule (``_check_system_hook``) still
    requires ``_parse_entry_script``'s stricter "plain arguments only"
    form.
    """
    try:
        tokens = shlex.split(entry)
    except ValueError:
        return None
    if not tokens or tokens[0] not in interpreters:
        return None
    if _contains_shell_metacharacters(tokens):
        return None
    for token in tokens[1:]:
        if token.startswith("-"):
            continue
        script = Path(token).as_posix()
        if script.startswith(f"{SCRIPTS_DIRECTORY}/") and script.endswith(".py"):
            return script
        return None
    return None


def _discover_test_scripts(repo_root: Path) -> list[str]:
    """Return every top-level ``scripts/test_*.py`` file's repo-relative path.

    Only the top-level ``scripts/`` directory is scanned: an existing
    ``scripts/test_*.py`` file always sits there, and a nested one (such
    as a tool subpackage's own ``test_*.py`` fixture) belongs to that
    subpackage, not the top-level gate suite this invariant protects.
    """
    scripts_dir = repo_root / SCRIPTS_DIRECTORY
    if not scripts_dir.is_dir():
        return []
    return sorted(
        f"{SCRIPTS_DIRECTORY}/{path.name}"
        for path in scripts_dir.glob("test_*.py")
        if path.is_file()
    )


def _config_hook_entries(data: object) -> list[object]:
    """Return every hook mapping across *data*'s ``repo: local`` entries.

    A non-``local`` ``repo:`` entry's hooks run from a VCS clone, outside
    this repository, so an ``entry:`` string that happens to match a
    ``scripts/test_*.py`` path there does not execute this repository's
    test suite; only a ``repo: local`` entry's hooks can register a local
    test script (issue #1019).
    """
    hooks: list[object] = []
    if not isinstance(data, dict):
        return hooks
    repos = data.get("repos")
    if not isinstance(repos, list):
        return hooks
    for entry in repos:
        if not isinstance(entry, dict):
            continue
        if entry.get("repo") != "local":
            continue
        entry_hooks = entry.get("hooks")
        if isinstance(entry_hooks, list):
            hooks.extend(entry_hooks)
    return hooks


def _hook_runs_gate_stage(
    hook: dict[str, object],
    default_stages: object,
) -> bool:
    """Return whether *hook* runs during the gate stage.

    This follows pre-commit's own stage resolution (``if not
    ret['stages']`` in ``pre_commit/repository.py``). A hook's own
    non-empty ``stages`` list wins. A missing or empty ``stages`` list
    falls back to the configuration's ``default_stages`` when that key
    is set (``_check_default_stages``); an empty ``default_stages`` list
    has no further fallback, so the hook then runs in no stage. When
    neither is set, pre-commit runs the hook in every stage, including
    the gate stage (issue #1063). ``_check_hook_stages`` stays stricter
    for the gate configuration itself: it rejects any ``stages`` list
    without the gate stage, an empty one included.
    """
    stages = hook.get("stages")
    if isinstance(stages, list) and stages:
        return GATE_STAGE in stages
    if isinstance(default_stages, list):
        return GATE_STAGE in default_stages
    return True


def _registered_test_scripts(data: object) -> set[str]:
    """Return every ``scripts/`` path a ``repo: local`` hook in *data* runs
    during the gate stage.

    A hook that is restricted away from the gate stage (``stages`` or an
    inherited ``default_stages`` without ``pre-commit``) never runs as
    part of a gate rehearsal, so it cannot register the script its entry
    names (issue #1019).
    """
    scripts: set[str] = set()
    default_stages = data.get("default_stages") if isinstance(data, dict) else None
    for hook in _config_hook_entries(data):
        if not isinstance(hook, dict):
            continue
        if not _hook_runs_gate_stage(hook, default_stages):
            continue
        entry = hook.get("entry")
        if not isinstance(entry, str):
            continue
        script = _registration_entry_script(entry)
        if script is not None:
            scripts.add(script)
    return scripts


def _test_script_registry(
    data: dict[str, object],
    config_path: Path,
    repo_root: Path,
    display: str,
) -> tuple[set[str], list[str]]:
    """Return every registered ``scripts/`` path plus sibling-load diagnostics.

    ADR-0005 splits the hook set across ``.pre-commit-config.yaml`` and
    ``.github/pre-commit-ci.yaml``; a suite hooked only in the other file
    from *config_path* must not be flagged as unregistered. *data* is
    *config_path*'s own already-parsed content, so it is reused instead
    of reread. A missing sibling file (merge skew, or an isolated test
    fixture with no CI configuration) contributes no extra scripts. A
    sibling file that exists but fails to load produces a diagnostic
    instead of being silently skipped: a parsing or encoding failure in
    the sibling configuration would otherwise mask its registrations and
    surface only as confusing "has no gate hook" diagnostics for scripts
    it does register (issue #1019).
    """
    registered = _registered_test_scripts(data)
    diagnostics: list[str] = []
    try:
        resolved_config = config_path.resolve()
    except OSError:
        resolved_config = config_path
    for name in (DEFAULT_CONFIG_NAME, CI_CONFIG_RELATIVE):
        candidate = repo_root / name
        if not candidate.exists():
            continue
        try:
            if candidate.resolve() == resolved_config:
                continue
        except OSError:
            continue
        sibling_data, error = _load_config(candidate)
        if error is not None:
            sibling_display = _display_path(candidate, repo_root)
            diagnostics.append(
                _violation(
                    display,
                    sibling_display,
                    f"sibling gate configuration failed to load: {error}",
                )
            )
            continue
        if sibling_data is not None:
            registered |= _registered_test_scripts(sibling_data)
    return registered, diagnostics


def _check_test_script_registration(
    registered: set[str],
    repo_root: Path,
    display: str,
) -> list[str]:
    """Require every top-level ``scripts/test_*.py`` file to run from a hook.

    ADR-0005's companion rule (``_check_companions``) only pairs a
    ``scripts/check_NAME.py`` checker with its own test
    (``scripts/test_check_NAME.py``); a standalone ``scripts/test_*.py``
    suite with no checker to pair against can be committed without ever
    being wired to a hook in either configuration, so it silently stops
    running in CI and pre-commit (issue #958). *registered* is every
    ``scripts/`` path a hook in either configuration executes
    (``_test_script_registry``), so a suite hooked only in
    ``.github/pre-commit-ci.yaml`` still counts.
    """
    diagnostics: list[str] = []
    for script in _discover_test_scripts(repo_root):
        if script in registered or script in ALLOWED_UNREGISTERED_TEST_SCRIPTS:
            continue
        message = (
            "has no gate hook in .pre-commit-config.yaml or "
            ".github/pre-commit-ci.yaml; add a hook that runs it, or add it "
            "to ALLOWED_UNREGISTERED_TEST_SCRIPTS with a comment naming what "
            "already exercises it"
        )
        diagnostics.append(_violation(display, script, message))
    return diagnostics


def _calls_unittest_main(statement: ast.If) -> bool:
    """Return whether *statement*'s body contains a call to ``unittest.main()``."""
    for stmt in statement.body:
        for node in ast.walk(stmt):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "main"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "unittest"
            ):
                return True
    return False


def _is_main_guard(statement: ast.stmt) -> bool:
    """Return whether *statement* is a top-level ``unittest.main()`` guard.

    Either comparison order (``__name__ == "__main__"`` or
    ``"__main__" == __name__``) counts: both are equivalent and valid
    Python, and nothing in this repository's test scripts relies on the
    order, so neither should pass unflagged were a future script to
    write it the other way. The guard's body must also contain a call
    to ``unittest.main()``; an unrelated ``__main__`` guard is not
    treated as this rule's terminating guard.
    """
    if not isinstance(statement, ast.If):
        return False
    test = statement.test
    if not (
        isinstance(test, ast.Compare)
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
    ):
        return False
    operands = (test.left, test.comparators[0])
    has_dunder_name = any(
        isinstance(operand, ast.Name) and operand.id == "__name__"
        for operand in operands
    )
    has_main_literal = any(
        isinstance(operand, ast.Constant) and operand.value == "__main__"
        for operand in operands
    )
    return has_dunder_name and has_main_literal and _calls_unittest_main(statement)


def _trailing_definition_label(statement: ast.stmt) -> str | None:
    """Return a diagnostic label for *statement*, or None when it is exempt.

    Only a class or function definition placed after the ``__main__``
    guard is silently unreachable the way issue #1053 describes: the
    interpreter never executes far enough to bind it once
    ``unittest.main()`` calls ``sys.exit()``. A trailing expression,
    assignment, or other statement there is unusual but not the failure
    mode this rule protects against, so it is left to other review.
    """
    if isinstance(statement, ast.ClassDef):
        return f"class {statement.name}"
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return f"function {statement.name}"
    return None


def _compound_child_blocks(statement: ast.stmt) -> list[list[ast.stmt]]:
    """Return the child statement lists belonging to compound *statement*."""
    if isinstance(statement, ast.If):
        return [statement.body, statement.orelse]
    if isinstance(statement, (ast.Try, ast.TryStar)):
        blocks = [statement.body, statement.orelse, statement.finalbody]
        for handler in statement.handlers:
            blocks.append(handler.body)
        return blocks
    if isinstance(statement, (ast.With, ast.AsyncWith)):
        return [statement.body]
    if isinstance(statement, (ast.For, ast.AsyncFor, ast.While)):
        return [statement.body, statement.orelse]
    if isinstance(statement, ast.Match):
        return [case.body for case in statement.cases]
    return []


def _collect_trailing_definitions(
    statements: list[ast.stmt], result: list[ast.stmt]
) -> None:
    for stmt in statements:
        if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            result.append(stmt)
        else:
            for block in _compound_child_blocks(stmt):
                _collect_trailing_definitions(block, result)


def _trailing_definitions(statements: list[ast.stmt]) -> list[ast.stmt]:
    """Return class and function definitions within *statements*, recursing into compound blocks.

    Does not recurse into the bodies of definitions themselves, so
    methods within a trailing class or nested functions within a
    trailing helper are not reported as duplicate diagnostics.
    """
    result: list[ast.stmt] = []
    _collect_trailing_definitions(statements, result)
    return result


def _check_test_script_main_placement(repo_root: Path, display: str) -> list[str]:
    """Require ``unittest.main()``'s guard to be each test script's final statement.

    ADR-0005 runs every top-level ``scripts/test_*.py`` suite as a
    direct interpreter invocation (``python3 scripts/test_<module>.py``)
    from a pre-commit hook, not through pytest discovery. When a class
    or function is defined after the top-level
    ``if __name__ == "__main__":`` guard that invokes
    ``unittest.main()``, ``unittest.main()`` calls ``sys.exit()`` once
    its own discovered tests finish, so the interpreter never executes
    far enough to bind that trailing definition. PR #1025 added four
    ``TestCase`` subclasses this way, across three commits; each ran
    zero tests and reported no failure, because the gate rehearsal and
    pre-commit both ran the file cleanly up to the point where it called
    ``sys.exit()`` (issue #1053). A script with no top-level
    ``unittest.main()`` guard is not this rule's concern; it is exempt
    here.
    """
    diagnostics: list[str] = []
    for script in _discover_test_scripts(repo_root):
        tree = _parse_repository_module(script, repo_root)
        if tree is None:
            continue
        main_index = next(
            (
                index
                for index, statement in enumerate(tree.body)
                if _is_main_guard(statement)
            ),
            None,
        )
        if main_index is None:
            continue
        for statement in _trailing_definitions(tree.body[main_index + 1 :]):
            label = _trailing_definition_label(statement)
            if label is None:
                continue
            message = (
                f"defines {label} after unittest.main(); move the "
                "__main__ block to the end of the file"
            )
            diagnostics.append(_violation(display, script, message))
    return diagnostics


def _name_bindings(tree: ast.Module) -> dict[str, list[ast.expr]]:
    """Return every value bound to each plain name in the script.

    The glob receiver is usually a local alias, such as
    ``scripts_dir = Path(__file__).resolve().parent``. A name can be
    bound in several functions to unrelated paths, so every binding is
    kept as a candidate instead of letting the last one win: a scan
    through any candidate that resolves under ``scripts/`` counts.
    """
    bindings: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    bindings.setdefault(target.id, []).append(node.value)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            bindings.setdefault(node.target.id, []).append(node.value)
    return bindings


def _candidates(
    expression: ast.expr,
    bindings: dict[str, list[ast.expr]],
    seen: frozenset[str],
) -> list[tuple[ast.expr, frozenset[str]]]:
    """Return each expression a plain-name alias can stand for.

    Every candidate carries the names already followed on its path, so
    a cyclic alias chain ends instead of recursing forever.
    """
    if not isinstance(expression, ast.Name):
        return [(expression, seen)]
    if expression.id in seen or expression.id not in bindings:
        return [(expression, seen)]
    followed = seen | {expression.id}
    resolved: list[tuple[ast.expr, frozenset[str]]] = []
    for value in bindings[expression.id]:
        resolved.extend(_candidates(value, bindings, followed))
    return resolved


def _denotes_entry_file(
    expression: ast.expr,
    bindings: dict[str, list[ast.expr]],
    seen: frozenset[str],
) -> bool:
    """Return True when *expression* can evaluate to the script's ``__file__``."""
    for candidate, followed in _candidates(expression, bindings, seen):
        if not isinstance(candidate, ast.Call):
            continue
        function = candidate.func
        if isinstance(function, ast.Name):
            if (
                function.id == "Path"
                and len(candidate.args) == 1
                and not candidate.keywords
                and isinstance(candidate.args[0], ast.Name)
                and candidate.args[0].id == "__file__"
            ):
                return True
        elif (
            isinstance(function, ast.Attribute)
            and function.attr in PATH_CHAIN_METHODS
            and _denotes_entry_file(function.value, bindings, followed)
        ):
            return True
    return False


def _normalize_directory(value: str) -> str | None:
    """Return *value* as a repo-relative POSIX directory, or None.

    Absolute paths and paths that climb above the repository root are
    rejected, so a scan can only name a directory inside the checkout.
    """
    if posixpath.isabs(value):
        return None
    normalized = posixpath.normpath(value)
    if normalized == ".." or normalized.startswith("../"):
        return None
    return normalized


def _join_directory(base: str, part: str) -> str | None:
    """Return *part* joined to the repo-relative directory *base*."""
    if posixpath.isabs(part):
        return None
    return _normalize_directory(posixpath.join(base, part))


def _directory_candidates(
    expression: ast.expr,
    bindings: dict[str, list[ast.expr]],
    script: str,
    seen: frozenset[str],
) -> list[str]:
    """Return the repo-relative directories a path expression can denote.

    The supported forms are the ones gate scripts use to reach the
    ``scripts/`` directory: ``Path("scripts")``, the ``parent`` of the
    script's ``__file__`` path, a ``resolve``/``absolute`` chain around
    either, and a constant path segment joined with ``/``. Anything
    else yields no candidate and is ignored rather than guessed at.
    """
    directories: list[str] = []
    for candidate, followed in _candidates(expression, bindings, seen):
        directories.extend(_directory_of(candidate, bindings, script, followed))
    return list(dict.fromkeys(directories))


def _directory_of(
    expression: ast.expr,
    bindings: dict[str, list[ast.expr]],
    script: str,
    seen: frozenset[str],
) -> list[str]:
    """Return the directories one already-resolved expression can denote."""
    if isinstance(expression, ast.Call):
        function = expression.func
        if isinstance(function, ast.Name) and function.id == "Path":
            if (
                len(expression.args) == 1
                and not expression.keywords
                and isinstance(expression.args[0], ast.Constant)
                and isinstance(expression.args[0].value, str)
            ):
                directory = _normalize_directory(expression.args[0].value)
                return [] if directory is None else [directory]
            return []
        if isinstance(function, ast.Attribute) and function.attr in PATH_CHAIN_METHODS:
            return _directory_candidates(function.value, bindings, script, seen)
        return []
    if isinstance(expression, ast.Attribute) and expression.attr == "parent":
        directories: list[str] = []
        if _denotes_entry_file(expression.value, bindings, seen):
            directories.append(_parent_directory(script))
        for base in _directory_candidates(expression.value, bindings, script, seen):
            directories.append(_parent_directory(base))
        return directories
    if isinstance(expression, ast.BinOp) and isinstance(expression.op, ast.Div):
        part = expression.right
        if not (isinstance(part, ast.Constant) and isinstance(part.value, str)):
            return []
        joined = [
            _join_directory(base, part.value)
            for base in _directory_candidates(expression.left, bindings, script, seen)
        ]
        return [directory for directory in joined if directory is not None]
    return []


def _is_scripts_scope(directory: str) -> bool:
    """Return True when *directory* is ``scripts/`` or one of its children."""
    return directory == SCRIPTS_DIRECTORY or directory.startswith(
        SCRIPTS_DIRECTORY + "/"
    )


def _is_glob_magic(part: str) -> bool:
    """Return True when a path segment holds a glob metacharacter."""
    return any(character in part for character in "*?[")


def _split_module_glob(pattern: str) -> tuple[str, str] | None:
    """Split a ``glob.glob`` pattern into a literal directory and a glob.

    ``glob.glob("scripts/*.py")`` becomes ``("scripts", "*.py")``. A
    pattern with no metacharacter names one file, and one that starts
    with a metacharacter has no literal directory, so neither is a
    directory scan.
    """
    parts = pattern.split("/")
    magic = next((i for i, part in enumerate(parts) if _is_glob_magic(part)), None)
    if magic is None or magic == 0:
        return None
    directory = _normalize_directory("/".join(parts[:magic]))
    if directory is None:
        return None
    return directory, "/".join(parts[magic:])


def _module_glob_scan(node: ast.Call) -> tuple[str, str] | None:
    """Return the scan one ``glob.glob``/``glob.iglob`` call makes, or None.

    The pattern is relative to the repository root, where pre-commit
    runs every hook, and must be a constant string. Both ``glob.glob``
    and a ``from glob import glob`` name call are recognized.
    """
    function = node.func
    is_module_call = (
        isinstance(function, ast.Attribute)
        and function.attr in MODULE_GLOB_FUNCTIONS
        and isinstance(function.value, ast.Name)
        and function.value.id == "glob"
    )
    is_name_call = (
        isinstance(function, ast.Name) and function.id in MODULE_GLOB_FUNCTIONS
    )
    if not (is_module_call or is_name_call):
        return None
    if not node.args or not (
        isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
    ):
        return None
    recursive = any(
        keyword.arg == "recursive"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in node.keywords
    )
    if any(keyword.arg != "recursive" for keyword in node.keywords):
        return None
    if "**" in node.args[0].value and not recursive:
        return None
    split = _split_module_glob(node.args[0].value)
    if split is None or not _is_scripts_scope(split[0]):
        return None
    return split


def _glob_method_pattern_argument(
    node: ast.Call,
) -> tuple[ast.expr, bool] | None:
    """Return the pattern and ``case_sensitive`` value of a glob method call.

    The pattern may be passed positionally or as the ``pattern=``
    keyword. ``Path.glob``/``rglob`` also accept a ``case_sensitive``
    keyword (Python 3.12+, one of ``GLOB_METHOD_SUPPORTED_KEYWORDS``);
    its constant boolean value is extracted and returned alongside the
    pattern, defaulting to True (case-sensitive) when the call omits
    it, rather than discarded -- discarding it previously
    under-approximated a ``case_sensitive=False`` scan on a
    case-sensitive filesystem (issue #751). A non-constant
    ``case_sensitive`` value falls back to True (case-sensitive)
    rather than discarding the whole scan: discarding it previously
    left Rule 2's required-trigger set missing the files this scan
    selects, a source of Rule 2 false positives (issue #792); the
    fallback still under-approximates a call that evaluates to
    ``case_sensitive=False`` at runtime, the same way an omitted
    keyword already does. An unrecognized keyword, or a call shaped
    any other way, remains unsupported rather than guessed at, and
    returns None.
    """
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
        if keyword.arg not in GLOB_METHOD_SUPPORTED_KEYWORDS:
            return None
        if not (
            isinstance(keyword.value, ast.Constant)
            and isinstance(keyword.value.value, bool)
        ):
            continue
        case_sensitive = keyword.value.value
    return pattern_node, case_sensitive


def _scripts_scan_patterns(
    tree: ast.Module, script: str
) -> list[tuple[str, str, bool]]:
    """Return the ``(directory, glob pattern, case_sensitive)`` scans.

    Only a scan of a directory under ``scripts/`` counts: the invariant
    protects a hook's coverage of repository gate scripts, not unrelated
    directory reads. The scan is a ``Path.glob``/``rglob`` call or a
    ``glob.glob``/``glob.iglob`` call. The pattern must be a constant
    string, passed positionally or as the ``pattern=`` keyword (for
    ``glob.glob``/``glob.iglob``, positionally only); a computed
    pattern is ignored rather than guessed at. ``case_sensitive`` is
    always True for ``glob.glob``/``glob.iglob``, which accept no such
    keyword, and reflects the call's own value for
    ``Path.glob``/``rglob``.
    """
    bindings = _name_bindings(tree)
    scans: list[tuple[str, str, bool]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        module_scan = _module_glob_scan(node)
        if module_scan is not None:
            directory, effective = module_scan
            scans.append((directory, effective, True))
            continue
        if not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr not in SCAN_REQUESTERS:
            continue
        result = _glob_method_pattern_argument(node)
        if result is None:
            continue
        pattern, case_sensitive = result
        if not (isinstance(pattern, ast.Constant) and isinstance(pattern.value, str)):
            continue
        effective = pattern.value
        if node.func.attr == "rglob":
            effective = posixpath.join("**", effective)
        for directory in _directory_candidates(
            node.func.value, bindings, script, frozenset()
        ):
            if _is_scripts_scope(directory):
                scans.append((directory, effective, case_sensitive))
    return list(dict.fromkeys(scans))


def _selection_patterns(
    hook: dict[str, object],
    config: dict[str, object],
) -> tuple[list[re.Pattern[str]], list[re.Pattern[str]], str | None]:
    """Return the include and exclude regexes pre-commit applies to a hook.

    pre-commit keeps a file when it matches the hook ``files:`` and the
    top-level ``files:`` and matches neither ``exclude:``. The third
    value is a diagnostic message for an unusable value, or None.
    """
    includes: list[re.Pattern[str]] = []
    excludes: list[re.Pattern[str]] = []
    sources = (
        ("files", hook, includes),
        ("exclude", hook, excludes),
        ("top-level files", config, includes),
        ("top-level exclude", config, excludes),
    )
    for label, source, target in sources:
        value = source.get(label.removeprefix("top-level "))
        if value is None:
            continue
        if not isinstance(value, str):
            return [], [], f"{label} must be a string regular expression"
        try:
            target.append(re.compile(value))
        except re.error:
            return [], [], f"{label} is not a valid Python regular expression"
    return includes, excludes, None


def _case_insensitive_glob(base: Path, pattern: str) -> list[Path]:
    """Return paths under *base* matching *pattern*, ignoring case.

    Reimplements enough of ``Path.glob`` for interpreters older than
    Python 3.12, which do not accept ``Path.glob``'s own
    ``case_sensitive`` parameter (issue #751): each ``/``-separated
    *pattern* segment matches one path component via
    :func:`fnmatch.translate`, compiled case-insensitively, except a
    literal ``**`` segment, which matches zero or more components the
    way ``Path.glob`` matches it. Directory symlinks discovered during
    ``**`` expansion are not recursed into, mirroring ``Path.glob``'s
    default ``recurse_symlinks=False`` (issue #792); literal segments
    continue to traverse symlinks.
    """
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
                entry for entry in entries if regex.match(entry.name)
            )
        candidates = next_candidates
    return candidates


def _resolve_glob_files(
    repo_root: Path,
    directory: str,
    glob_pattern: str,
    case_sensitive: bool,
) -> list[str]:
    """Return sorted repo-relative files matching a glob pattern.

    *case_sensitive* mirrors the value a ``Path.glob``/``rglob`` call
    passes: False evaluates the match case-insensitively, so a scan
    like ``Path.glob("*.PY", case_sensitive=False)``, which matches
    ``helper.py`` at runtime, is not under-approximated as matching
    nothing on a case-sensitive filesystem (issue #751).
    ``Path.glob`` only accepts its own ``case_sensitive`` parameter on
    Python 3.12+; below that floor, case-insensitive matching is
    evaluated directly (``_case_insensitive_glob``) instead, so the
    result is accurate on any supported interpreter.
    """
    base = repo_root / directory
    try:
        if case_sensitive:
            unsorted_matches = base.glob(glob_pattern)
        elif sys.version_info >= (3, 12):
            unsorted_matches = base.glob(glob_pattern, case_sensitive=False)
        else:
            unsorted_matches = _case_insensitive_glob(base, glob_pattern)
        matches = sorted(unsorted_matches, key=lambda path: path.as_posix())
    except (OSError, ValueError, NotImplementedError):
        return []
    files: list[str] = []
    for match in matches:
        if not match.is_file():
            continue
        try:
            files.append(match.relative_to(repo_root).as_posix())
        except ValueError:
            continue
    return files


def _unmatched_scanned_files(
    repo_root: Path,
    directory: str,
    glob_pattern: str,
    selection: tuple[list[re.Pattern[str]], list[re.Pattern[str]]],
    case_sensitive: bool,
) -> list[str]:
    """Return the files a glob selects that the hook's selection skips."""
    includes, excludes = selection
    unmatched: list[str] = []
    for relative in _resolve_glob_files(
        repo_root, directory, glob_pattern, case_sensitive
    ):
        included = all(pattern.search(relative) for pattern in includes)
        excluded = any(pattern.search(relative) for pattern in excludes)
        if not included or excluded:
            unmatched.append(relative)
    return unmatched


def _scanned_files_message(
    script: str,
    glob_pattern: str,
    unmatched: list[str],
) -> str:
    """Return the diagnostic for one uncovered scan."""
    shown = ", ".join(f'"{name}"' for name in unmatched[:3])
    if len(unmatched) > 3:
        shown += f", and {len(unmatched) - 3} more"
    return (
        f"the files:/exclude: selection skips {shown}, which "
        f'"{script}" scans with glob "{glob_pattern}"; widen files:, '
        "narrow exclude:, or set always_run: true so the hook runs for "
        "every file the scan reads (ADR-0005)"
    )


def _check_file_triggers(
    hook: object,
    config: dict[str, object],
    subject: str,
    display: str,
    repo_root: Path,
) -> list[str]:
    """Require a hook's effective trigger to cover every script its entry scans.

    The effective trigger is ``always_run: true``, or a file that
    matches ``files:`` and the top-level ``files:`` and matches neither
    ``exclude:`` (hook or top-level). A hook with no ``files:`` key
    matches every path. Each regex is applied the way pre-commit
    applies it: ``re.search`` against the repo-relative POSIX path.
    """
    script = _hook_entry_script(hook)
    if script is None or not isinstance(hook, dict):
        return []
    if hook.get("always_run") is True:
        return []
    path = repo_root / script
    if not _is_inside_scripts(path, repo_root):
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, SyntaxError):
        return []
    scans = _scripts_scan_patterns(tree, script)
    if not scans:
        return []
    includes, excludes, error = _selection_patterns(hook, config)
    if error is not None:
        return [_violation(display, subject, error)]
    diagnostics: list[str] = []
    for directory, glob_pattern, case_sensitive in scans:
        unmatched = _unmatched_scanned_files(
            repo_root, directory, glob_pattern, (includes, excludes), case_sensitive
        )
        if unmatched:
            diagnostics.append(
                _violation(
                    display,
                    subject,
                    _scanned_files_message(script, glob_pattern, unmatched),
                )
            )
    return diagnostics


def _glob_scan_files(
    repo_root: Path,
    directory: str,
    glob_pattern: str,
    case_sensitive: bool,
) -> set[str]:
    """Return the repo-relative files one directory glob scan selects.

    Unlike ``_unmatched_scanned_files``, every selected file is
    returned: the trigger-precision check (Rule 2) adds the whole set
    to a hook's required triggers instead of comparing it against the
    hook's selection.
    """
    return set(_resolve_glob_files(repo_root, directory, glob_pattern, case_sensitive))


def _module_covers(tree: ast.Module) -> set[str]:
    """Return repository-relative paths declared in module-level COVERS."""
    covered: set[str] = set()
    for statement in tree.body:
        value = None
        if (
            isinstance(statement, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "COVERS"
                for target in statement.targets
            )
        ) or (
            isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
            and statement.target.id == "COVERS"
        ):
            value = statement.value
        if value is None:
            continue
        if isinstance(value, (ast.Tuple, ast.List, ast.Set)):
            for element in value.elts:
                if isinstance(element, ast.Constant) and isinstance(element.value, str):
                    covered.add(element.value)
        elif isinstance(value, ast.Constant) and isinstance(value.value, str):
            covered.add(value.value)
    return covered


def _is_test_script(script: str) -> bool:
    """Return True when *script* names a ``scripts/test_NAME.py`` module."""
    return script.rsplit("/", 1)[-1].startswith("test_")


def _required_trigger_scripts(
    script: str,
    tree: ast.Module,
    repo_root: Path,
) -> set[str]:
    """Return the scripts/*.py files one test hook may legitimately trigger on.

    ADR-0005 Rule 2 (issue #731): a test hook's effective trigger must
    name only a script the entry script imports directly or
    transitively (``_scan_entry_imports``), a script a directory scan
    in the entry script requires (ADR-0005 Rule 1,
    ``_scripts_scan_patterns``), a script declared in the entry
    module's ``COVERS`` tuple, or a declared consumer of a shared
    helper the entry script reaches (``HELPER_CONSUMERS``). A required
    script's own companion test script (``_companion_test_script``) is
    required alongside it, so a hook may trigger on a checker and its
    test together.
    """
    dependencies = _scan_entry_imports(script, tree, repo_root).visited
    required = set(dependencies)
    for helper, consumers in HELPER_CONSUMERS.items():
        cluster = {helper, *consumers}
        if dependencies & cluster:
            required |= cluster
    for directory, glob_pattern, case_sensitive in _scripts_scan_patterns(tree, script):
        required |= _glob_scan_files(repo_root, directory, glob_pattern, case_sensitive)
    required |= _module_covers(tree)
    for member in list(required):
        if not _is_test_script(member):
            required.add(_companion_test_script(member))
    return required


def _trigger_precision_message(script: str, unrelated: list[str]) -> str:
    """Return the diagnostic for a test hook's unrelated trigger scripts."""
    shown = ", ".join(f'"{name}"' for name in unrelated[:3])
    if len(unrelated) > 3:
        shown += f", and {len(unrelated) - 3} more"
    return (
        f'the files: trigger also matches {shown}, which "{script}" '
        "neither imports nor exercises; narrow files: to the related "
        "scripts, or declare the relationship in COVERS "
        "(ADR-0005)"
    )


def _check_trigger_precision(
    hook: object,
    config: dict[str, object],
    subject: str,
    display: str,
    repo_root: Path,
) -> list[str]:
    """Require a test hook's files: trigger to name only related scripts.

    ADR-0005 Rule 2 (issue #731, following #687/#690): a hook whose
    entry runs a ``scripts/test_*.py`` module and sets a hook-level
    ``files:`` regex must not list a ``scripts/*.py`` file the entry
    script neither imports nor exercises (``_required_trigger_scripts``).
    An unrelated trigger makes pre-commit run the hook on commits that
    cannot affect its outcome (issue #673). Candidate checks inspect
    top-level ``scripts/*.py`` files, matched case-sensitively --
    this enumeration lists this repository's own filenames rather
    than evaluating a scanned script's ``case_sensitive`` value, so it
    does not vary with any hook's scan. A hook with no hook-level
    ``files:`` key names no specific script at the hook level, so this
    rule does not apply; ``always_run: true`` likewise runs with no file
    match.
    """
    script = _hook_entry_script(hook)
    if script is None or not isinstance(hook, dict) or not _is_test_script(script):
        return []
    if hook.get("always_run") is True:
        return []
    if not isinstance(hook.get("files"), str):
        return []
    path = repo_root / script
    if not _is_inside_scripts(path, repo_root):
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, SyntaxError):
        return []
    includes, excludes, error = _selection_patterns(hook, config)
    if error is not None:
        return []
    required = _required_trigger_scripts(script, tree, repo_root)
    unrelated: list[str] = []
    for relative in _resolve_glob_files(
        repo_root, SCRIPTS_DIRECTORY, "*.py", case_sensitive=True
    ):
        if relative in required:
            continue
        included = all(pattern.search(relative) for pattern in includes)
        excluded = any(pattern.search(relative) for pattern in excludes)
        if included and not excluded:
            unrelated.append(relative)
    if not unrelated:
        return []
    return [_violation(display, subject, _trigger_precision_message(script, unrelated))]


def check_config(config_path: Path, repo_root: Path = REPO_ROOT) -> GateReport:
    """Check one gate configuration file against the gate invariant.

    *config_path* is the gate configuration to check; the ``scripts/``
    paths that its system entries name resolve against *repo_root*.
    """
    display = _display_path(config_path, repo_root)
    data, error = _load_config(config_path)
    if error is not None:
        return GateReport(display, 0, [f"ERROR: {display}: {error}"])

    repos = data.get("repos")
    if not isinstance(repos, list):
        message = "gate configuration must define a 'repos' list"
        return GateReport(display, 0, [f"ERROR: {display}: {message}"])

    diagnostics = _check_default_stages(data, display)
    local_hooks: list[tuple[object, str]] = []
    for entry in repos:
        entry_diagnostics, hooks = _check_repo_entry(entry, display)
        diagnostics.extend(entry_diagnostics)
        local_hooks.extend(hooks)

    entry_scripts: set[str] = set()
    entry_script_ids: dict[str, str] = {}
    checkers: list[tuple[str, str]] = []
    hooks_checked = 0
    for hook, repo_value in local_hooks:
        hooks_checked += 1
        subject = _hook_subject(hook, repo_value)
        diagnostics.extend(_check_hook(hook, subject, display, repo_root))
        diagnostics.extend(
            _check_file_triggers(hook, data, subject, display, repo_root)
        )
        diagnostics.extend(
            _check_trigger_precision(hook, data, subject, display, repo_root)
        )
        script = _system_script(hook)
        if script is not None:
            entry_scripts.add(script)
            hook_id = hook.get("id") if isinstance(hook, dict) else None
            if isinstance(hook_id, str) and hook_id:
                entry_script_ids[script] = hook_id
            if _is_checker_script(script):
                checkers.append((subject, script))
    diagnostics.extend(
        _check_companions(checkers, entry_scripts, entry_script_ids, display)
    )
    test_script_registry, sibling_diagnostics = _test_script_registry(
        data, config_path, repo_root, display
    )
    diagnostics.extend(sibling_diagnostics)
    diagnostics.extend(
        _check_test_script_registration(test_script_registry, repo_root, display)
    )
    diagnostics.extend(_check_test_script_main_placement(repo_root, display))
    if hooks_checked == 0:
        diagnostics.append(
            f"ERROR: {display}: gate configuration must define at least "
            "one hook; an empty gate protects nothing"
        )
    return GateReport(display, hooks_checked, diagnostics)


def main(argv: list[str] | None = None) -> int:
    """Check the gate configuration and print one diagnostic per violation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help="positional file arguments are accepted and ignored for CLI compatibility with sibling check scripts",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=REPO_ROOT / DEFAULT_CONFIG_NAME,
        help="gate configuration file to check (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    report = check_config(args.config)
    for diagnostic in report.diagnostics:
        print(diagnostic, file=sys.stderr)
    if report.diagnostics:
        return 1
    print(
        f"GATE INVARIANT PASSED: {report.hooks_checked} hook(s) checked "
        f"in {report.config_display}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
