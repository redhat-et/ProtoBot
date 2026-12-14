#!/usr/bin/env python3
"""Rehearse the gate in the restricted environment the CI job builds.

The ``gate-rehearsal`` CI job proves the gate invariant (ADR-0005,
``docs/decisions/0005-commit-hook-framework.md``): the gate
configuration passes with a fresh ``PRE_COMMIT_HOME`` when VCS access
is denied, the default-branch refs are absent, and the minimal PATH
holds no Go, Node, or uvx toolchain. The job used to hold that
rehearsal as inline shell. The environment therefore existed only in
CI, and a hook test that ran a denied command passed locally and
failed only in CI (issue #671; ``scripts/test_select_comparison_base.py``
ran ``bash``).

This script owns the rehearsal for both audiences. CI and a developer
run the same code path, so a denied command fails with the same
diagnostic everywhere. The script rehearses a COPY of the repository in
a temporary directory. The CI job used to rehearse its checkout in
place, where a detached HEAD and deleted default-branch refs were
acceptable. A developer's worktree must keep its refs and edits, so a
copy is the local-safe form of the same rehearsal. The copy keeps
uncommitted edits, so the default rehearses the working tree; ``--rev``
resets the copy to a committed revision and removes files that the
revision did not commit, ignored files included.

Only the copy is trusted. The copy always receives a fresh git directory
built from a clone of the source repository, so a copied ``.git/config``
cannot redirect a setup command: a local ``core.worktree`` would otherwise
make a ``git reset --hard`` or ``git add --all`` act on another
repository's working tree. The job run intentionally inherits the process
environment, so the script removes every git variable that redirects a
command at another repository (``REPOSITORY_REDIRECT_VARIABLES``) and
every variable that injects git configuration
(``GIT_CONFIGURATION_VARIABLES``) from every command it runs. A caller
with ``GIT_DIR`` exported would otherwise point a setup command at the
caller's repository, and a caller's ``GIT_CONFIG_GLOBAL`` could supply
``core.hooksPath`` and run a hook during setup. Git also reads its global
configuration and ignore file from ``XDG_CONFIG_HOME`` independently of
``HOME``, so ``HOST_CONFIGURATION_VARIABLES`` removes that value too.

The caller's configuration is untrusted in another way: the default
global and system files can run a command or change what setup reads. A
global ``filter.*.clean`` runs during ``git add --all``, a
``filter.*.smudge`` runs during ``git reset --hard``, and a
``url.*.insteadOf`` rewrites the clone source. Every setup git command
therefore carries ``SETUP_CONFIGURATION_ENVIRONMENT``, which names
``/dev/null`` as the global and system configuration and disables the
system file, and a fresh empty ``HOME``, so no global ignore file,
template, or attributes file resolves from the caller. Every setup git
command also carries a command-line ``core.hooksPath`` that names an
empty directory, which outranks a global, system, or included setting.
The copy's own hooks directory is removed and ``core.hooksPath``,
``core.fsmonitor``, and ``core.worktree`` are unset as a second line of
defence.

The ``rehearse-gate`` task in ``ci/Makefile`` runs this script. The
script stays in ``scripts/`` so the gate checks and their tests stay
together.

Usage::

    python3 scripts/rehearse_gate.py                    # working tree
    python3 scripts/rehearse_gate.py --rev REV          # a revision
    python3 scripts/rehearse_gate.py --keep             # keep the copy
    python3 scripts/rehearse_gate.py --quiet            # log only
    python3 scripts/rehearse_gate.py --pre-commit PATH --python PATH
    python3 scripts/rehearse_gate.py --no-invariant     # skip the preflight

Before it copies the repository or builds a toolchain, the script runs
``scripts/check_gate_invariant.py`` against the working tree as a
preflight step (ADR-0005), even under ``--rev``: the preflight checks
the working tree's gate configuration, not the revision the copy is
reset to. ``ci/run.py``'s ``rehearse-gate`` task already ran this
check as a separate step ahead of this script, but a developer or agent
who runs ``python3 scripts/rehearse_gate.py`` directly, the command
``AGENTS.md`` names for pre-push rehearsal, never saw it: the invariant
check existed only in the CI wrapper. A gate configuration that violates
ADR-0005 could therefore rehearse clean locally and fail in CI (issue
#830). The preflight closes that gap: it runs in both callers now, fails
fast (under a second, no temporary copy) on a violation, and prints the
same diagnostics ``scripts/check_gate_invariant.py`` always has. Pass
``--no-invariant`` to skip it during isolated debugging of the rehearsal
itself.

Without ``--pre-commit``, the script builds a virtual environment in
the temporary directory and installs
``pre-commit==FULLSEND_PRE_COMMIT_VERSION``, the version the Fullsend
sandbox ships. Each of the two runs installs its hook environments from
PyPI into a fresh ``PRE_COMMIT_HOME``: network access to PyPI is part of
the gate invariant, and the runs must not share hook environments.

Only Python standard library modules are imported at module scope, so the
script does not depend on a POSIX utility. The preflight is the one run-time
exception: it imports ``scripts/check_gate_invariant.py``, whose
``_load_config`` imports PyYAML, deferred to that function body, when parsing
the gate configuration. The ``test-rehearse-gate`` hook declares
``pyyaml==6.0.4`` in its ``additional_dependencies``; a direct run of this
script needs PyYAML in the ambient environment (or pass ``--no-invariant`` to
skip the preflight).

The script diverges from the inline step in these ways:

* It rehearses a copy, not the checkout.
* It creates a fresh ``HOME`` for each run, as well as a fresh
  ``PRE_COMMIT_HOME``, so both start empty.
* It keeps the source repository's ``origin`` URL in the copy. The
  copy's git directory always comes from a clone, and a clone made from a
  linked worktree points ``origin`` at the local source; the allowed
  ``file`` protocol would then let a hook fetch. CI denies that fetch.
* It checks ``--pre-commit`` against the Fullsend pin, because a
  rehearsal on another version proves nothing.

ADR-0005, as amended for issue #671, names only ``git``, ``python3``, and
``pre-commit`` in the minimal PATH. No other command resolves there, so a
hook that needs one fails the rehearsal as it fails in the Fullsend
sandbox. When a virtual environment supplies the toolchain, the minimal
PATH directory sits inside that environment (``minimal_bin_directory``).
A ``python3`` symlink that leaves its environment directory makes CPython
run the base interpreter, which reads no ``pyvenv.cfg`` and so loses the
environment's site-packages. The gate hooks that run
``python3 scripts/...`` need them, because PyYAML is a pre-commit
dependency.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from collections.abc import Callable, Mapping
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# ── Authoritative constants ─────────────────────────────────────

# The minimal PATH holds exactly these three tools (ADR-0005,
# Rehearsal). This three-tool set is authoritative: the rehearsal adds
# no POSIX utility, so a hook that shells out to bash, grep, or ls fails
# here as it would in the Fullsend sandbox. A gate hook that needs a
# fourth command needs an amendment, not a wider PATH.
MINIMAL_PATH_TOOLS: tuple[str, ...] = ("git", "python3", "pre-commit")

# These tools must stay absent from the minimal PATH. The gate may not
# need the Go toolchain or Node toolchain, and uvx would let a hook
# install a tool the gate did not declare.
FORBIDDEN_PATH_TOOLS: tuple[str, ...] = ("go", "gofmt", "node", "npm", "uvx")

# The minimal PATH directory names. A plain interpreter keeps the
# directory in the rehearsal work root; a virtual environment keeps it
# inside the environment, so the ``python3`` symlink stays in it (see
# ``minimal_bin_directory``). The virtual-environment directory is
# unique per rehearsal, so a pre-existing directory is never reused or
# removed.
MINIMAL_BIN_DIRECTORY_NAME = "bin"
GATE_BIN_DIRECTORY_PREFIX = "gate-bin."

# The marker file at a virtual environment root, two directories above
# its ``bin/python3``. CPython reads it to find the environment's
# site-packages.
VIRTUAL_ENVIRONMENT_MARKER_FILE = "pyvenv.cfg"

# The repository the deny probe names. It is the repository the gate
# once cloned; the deny rule establishes the condition, and the probe
# only confirms that the rule is active (ADR-0005, Rehearsal).
PRE_COMMIT_HOOKS_REPOSITORY = "https://github.com/pre-commit/pre-commit-hooks"

# The closed skip exception list (ADR-0005, Rehearsal): only these two
# hooks may skip, and only because no tracked file matches them. A new
# hook needs a tracked matching file or an amendment. The entries are
# hook ids, and the skip predicate sees the display ``name`` pre-commit
# prints. Names equal ids for these two hooks in the gate configuration,
# and a unit test fails if that stops holding. The script does not
# parse YAML to resolve a display name to an id; a differing name fails
# closed as a disallowed hook.
ALLOWED_SKIP_HOOKS = frozenset({"check-toml", "check-xml"})
ALLOWED_SKIP_REASON = "no files to check"

# The environment both runs carry. The isolated run holds exactly these
# variables; the job run inherits the process environment and overrides
# them. The job run also drops every variable in
# UNTRUSTED_ENVIRONMENT_VARIABLES, so an inherited redirect, injected
# configuration, or XDG configuration cannot reach the hooks.
GATE_ENVIRONMENT_VARIABLES: tuple[str, ...] = (
    "PATH",
    "PRE_COMMIT_HOME",
    "HOME",
    "LANG",
    "GIT_ALLOW_PROTOCOL",
    "GIT_TERMINAL_PROMPT",
)

# Git reads these variables before it reads the directory the script
# names. GIT_DIR and GIT_WORK_TREE redirect the repository and the work
# tree, GIT_INDEX_FILE redirects the index, and the rest redirect the git
# directory layout, object store, and path resolution. GIT_GRAFT_FILE
# redirects the deprecated grafts file that normally lives at
# <GIT_DIR>/info/grafts; grafts rewrite a commit's recorded parents, so a
# caller-named grafts file could make a rebase or merge-base check in the
# rehearsal see fabricated ancestry. The job run intentionally inherits
# the process environment, so every command strips these: otherwise a
# caller with GIT_DIR exported could point a setup command (for example
# the update-ref that deletes a ref) at the caller's repository and
# change its refs or working tree. The copy must stay the only repository
# the rehearsal touches.
REPOSITORY_REDIRECT_VARIABLES: tuple[str, ...] = (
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
)

# Git also reads configuration-injection variables before any file or
# command-line setting. GIT_CONFIG names one configuration file,
# GIT_CONFIG_GLOBAL and GIT_CONFIG_SYSTEM name an alternate global or
# system configuration file, GIT_CONFIG_NOSYSTEM decides whether the
# system file is read at all, and GIT_CONFIG_PARAMETERS and the
# GIT_CONFIG_COUNT family inject settings without a file. A caller's
# configuration can then supply ``core.hooksPath``, and a
# ``post-checkout`` hook runs during ``prepare_copy``; it can also
# redirect the copy's setup writes (``mirror_origin_remote`` and
# ``neutralize_copy_configuration``) at a caller-named file. The set is
# closed: a test compares it, so a new name must be added here. The
# family form is matched by prefix below, because its suffix is a number.
GIT_CONFIGURATION_VARIABLES: tuple[str, ...] = (
    "GIT_CONFIG",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_NOSYSTEM",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
)

# GIT_CONFIG_KEY_<n> names an injected key and GIT_CONFIG_VALUE_<n> gives
# its value. The numeric suffix varies, so the names are matched by
# prefix.
GIT_CONFIGURATION_VARIABLE_PREFIXES: tuple[str, ...] = (
    "GIT_CONFIG_KEY_",
    "GIT_CONFIG_VALUE_",
)

# Git reads its global configuration from
# ``$XDG_CONFIG_HOME/git/config`` and its global ignore file from
# ``$XDG_CONFIG_HOME/git/ignore``, both independently of ``HOME``. A
# caller's value could therefore supply ``core.hooksPath`` (a
# ``post-checkout`` hook runs during ``prepare_copy``) or
# ``core.excludesFile`` (a file disappears from ``git add --all``) in a
# gate run, so the variable is untrusted like the git configuration
# channels. The runs replace ``HOME`` but not ``XDG_CONFIG_HOME``, and the
# isolated run starts empty, so only the job run needs the strip. The set
# is closed: a test compares it, so a new name must be added here.
HOST_CONFIGURATION_VARIABLES: tuple[str, ...] = ("XDG_CONFIG_HOME",)

# Every variable the script removes from a command environment: the
# redirect set, the configuration-injection set, and the host
# configuration set. A single closed union keeps the channels together,
# so a command cannot be stripped of one and left open to another.
UNTRUSTED_ENVIRONMENT_VARIABLES: tuple[str, ...] = (
    *REPOSITORY_REDIRECT_VARIABLES,
    *GIT_CONFIGURATION_VARIABLES,
    *HOST_CONFIGURATION_VARIABLES,
)

# The name of the empty directory that every setup git command names as
# ``core.hooksPath``. A command-line ``-c`` setting has the highest
# precedence, so it defeats a global, system, or included hook path.
EMPTY_HOOKS_DIRECTORY_NAME = "empty-hooks"

# The name of the empty HOME that every setup git command carries, beside
# the empty hooks directory in the rehearsal work root. One fresh
# directory per rehearsal stops a global ignore file, template, or
# attributes file from resolving from the caller's home.
SETUP_HOME_DIRECTORY_NAME = "setup-home"

# The configuration environment every setup git command carries. Only the
# copy is trusted; the caller's configuration is not. Without this, a
# global ``filter.*.clean`` runs during ``git add --all``, a
# ``filter.*.smudge`` runs during ``git reset --hard``, and a
# ``url.*.insteadOf`` rewrites the clone source. ``/dev/null`` is an empty
# file, so the setup commands read no global or system configuration. The
# untrusted-variable strip removes these three names first, so the job and
# gate environments cannot supply a real file; the setup environment then
# sets them explicitly.
SETUP_CONFIGURATION_ENVIRONMENT: Mapping[str, str] = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
}

# Unicode categories that can break or spoof a log line. Cc holds the C0
# and C1 control characters; Zl and Zp hold U+2028 and U+2029, the line
# and paragraph separators that some readers treat as line breaks. Cf
# holds the format characters: the bidi overrides U+202A-U+202E and
# U+2066-U+2069 and the zero-width U+200B-U+200D can reorder or hide
# console text. Cs holds lone surrogates and Co holds private-use
# characters, both of which a terminal may render unpredictably.
REMOVED_CHARACTER_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Zl", "Zp"})


DEFAULT_BRANCH_REFS: tuple[str, ...] = (
    "refs/heads/main",
    "refs/remotes/origin/main",
)

# pre-commit prints a passing hook's output only with --verbose, so the
# skip predicate can see an ``OK (skipped=N)`` test summary.
# --color=never keeps the saved log free of ANSI escapes.
GATE_RUN_ARGUMENTS: tuple[str, ...] = (
    "run",
    "--all-files",
    "--verbose",
    "--color=never",
)

# Copied into the rehearsal copy. A nested worktree and a bytecode cache
# are host state, not repository content. The copy's git directory is
# always built by ``materialize_git_directory``, so the source ``.git``
# (a directory in a checkout, a link file in a linked worktree) is never
# copied: a copied configuration could redirect a setup command.
#
# ``shutil.ignore_patterns`` matches each entry's basename against every
# directory level it visits, so ``.worktrees`` excludes any entry named
# ``.worktrees`` at any depth. A Claude Code session worktree lives at
# ``.claude/worktrees/`` instead (issue #734): its basename is
# ``worktrees`` with no leading dot, which the basename pattern never
# matches, so ``copy_repository`` needs a second check for the
# ``.claude`` parent specifically.
COPY_IGNORE_PATTERNS: tuple[str, ...] = (".worktrees", "__pycache__")
GIT_DIRECTORY_NAME = ".git"
CLAUDE_DIRECTORY_NAME = ".claude"
CLAUDE_WORKTREES_DIRECTORY_NAME = "worktrees"

# A hook id, a skip reason, and a raw log line are repository data. The
# sanitizer caps each value so one crafted line cannot flood the log.
MAX_LOG_VALUE_CHARS = 200

# A skipped hook prints one line: <hook>....(<reason>)Skipped.
_SKIPPED_LINE_PATTERN = re.compile(r"([^.]+)\.+\((.*)\)Skipped")

# A pytest summary reports a positive skip count followed by a comma or
# a space: ``2 skipped in 0.04s`` and ``1 skipped, 5 passed``. A zero
# count is not a skipped test, and the unittest form ``(skipped=N)`` is
# matched separately.
_PYTEST_SKIP_PATTERN = re.compile(r"\b[1-9]\d* skipped(?:,|\s|$)")

_SEED_USER_EMAIL = "gate-rehearsal@example.com"
_SEED_USER_NAME = "Gate rehearsal"


class ConfigurationError(Exception):
    """A usage or configuration error: exit 2 without rehearsing."""


class RehearsalError(Exception):
    """A gate failure: exit 1 and keep the rehearsal copy."""


# ── Sanitization ────────────────────────────────────────────────


def sanitize_log_value(value: str) -> str:
    """Return *value* safe to place in a workflow command or log line.

    The sanitizer escapes ``%`` as ``%25``, so the runner cannot decode
    ``%0A`` or ``%0D`` in repository data into a line break. It removes
    control, separator, and format characters: control characters and
    the line and paragraph separators U+2028 and U+2029 break a line, and
    format characters, the bidi overrides and zero-width sequences among
    them, can spoof or hide console text. It also removes lone surrogates
    and private-use characters, and it caps the value at 200 characters.
    Every hook id, skip reason, and quoted raw log line passes through
    here before it reaches the runner.
    """
    escaped = value.replace("%", "%25")
    cleaned = "".join(
        ch
        for ch in escaped
        if unicodedata.category(ch) not in REMOVED_CHARACTER_CATEGORIES
    )
    return cleaned[:MAX_LOG_VALUE_CHARS]


def error_annotation(message: str) -> None:
    """Emit one GitHub error annotation for the runner.

    The annotation is one line: control characters are removed so a
    message that quotes command output cannot forge runner output.
    """
    escaped = message.replace("%", "%25")
    print(f"::error::{''.join(ch for ch in escaped if ch.isprintable())}")


def _emit(line: str) -> None:
    """Print one informational line to stdout."""
    print(line)


# ── Skip predicate ──────────────────────────────────────────────


def parse_skipped_line(line: str) -> tuple[str, str] | None:
    """Return the hook id and skip reason of one ``Skipped`` line.

    ``None`` means the line is a skip in a form the rehearsal cannot
    parse, which fails the run: the rehearsal must record every skipped
    hook with its reason.
    """
    match = _SKIPPED_LINE_PATTERN.fullmatch(line)
    if match is None:
        return None
    return match.group(1), match.group(2)


def skipped_test_lines(lines: list[str]) -> list[str]:
    """Return every line that reports a skipped test.

    pre-commit exits 0 when a test skips, so the exit code is not
    evidence. unittest prints ``OK (skipped=N)`` and pytest prints a
    positive count followed by a comma or a space, for example
    ``2 skipped in 0.04s`` and ``1 skipped, 5 passed``.
    """
    return [
        line
        for line in lines
        if "skipped=" in line or _PYTEST_SKIP_PATTERN.search(line) is not None
    ]


def fail_on_skip(log_path: Path) -> None:
    """Fail unless every skipped hook is an allowed, reasonless skip.

    The exception list is closed (ADR-0005, Rehearsal). Every other
    skipped hook, every skipped test, and every skip line the rehearsal
    cannot parse fails the run. The run log is read, so the exit code
    alone cannot hide a skip.
    """
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise RehearsalError(
            f"cannot read the run log {log_path} ({type(error).__name__})"
        ) from error
    # Split on "\n" only: bash's grep and read split on the newline
    # byte, so str.splitlines() would invent a line boundary at U+2028,
    # U+2029, and the other characters it treats as breaks.
    lines = text.split("\n")

    test_skips = skipped_test_lines(lines)
    if test_skips:
        _emit(f"A test was skipped; see {log_path}")
        for line in test_skips:
            _emit(f"  {sanitize_log_value(line)}")
        raise RehearsalError(f"A test was skipped; see {log_path}")

    for line in lines:
        if not line.endswith("Skipped"):
            continue
        parsed = parse_skipped_line(line)
        if parsed is None:
            raise RehearsalError(
                "A hook was skipped in a form the rehearsal cannot parse: "
                f"{sanitize_log_value(line)}"
            )
        hook, reason = parsed
        _emit(
            f"Skipped hook: {sanitize_log_value(hook)} ({sanitize_log_value(reason)})"
        )
        if hook not in ALLOWED_SKIP_HOOKS:
            raise RehearsalError(
                f"Hook {sanitize_log_value(hook)} was skipped; only "
                f"check-toml and check-xml may skip; see {log_path}"
            )
        if reason != ALLOWED_SKIP_REASON:
            raise RehearsalError(
                f"Hook {sanitize_log_value(hook)} was skipped for another "
                f'reason: "{sanitize_log_value(reason)}"; see {log_path}'
            )


# ── Environment ─────────────────────────────────────────────────


def is_untrusted_variable(name: str) -> bool:
    """Return True when *name* is a git or host variable the script removes."""
    return name in UNTRUSTED_ENVIRONMENT_VARIABLES or name.startswith(
        GIT_CONFIGURATION_VARIABLE_PREFIXES
    )


def without_untrusted_variables(environment: Mapping[str, str]) -> dict[str, str]:
    """Return *environment* without the untrusted variables.

    Git reads ``GIT_DIR`` and the other members of
    ``REPOSITORY_REDIRECT_VARIABLES`` before it reads ``cwd``, so a
    command that carries one acts on a repository the script did not
    name. It reads the configuration-injection members of
    ``GIT_CONFIGURATION_VARIABLES`` before any file, so a command that
    carries one can run a ``core.hooksPath`` hook during setup. It also
    reads ``$XDG_CONFIG_HOME/git/config`` and
    ``$XDG_CONFIG_HOME/git/ignore`` from the member of
    ``HOST_CONFIGURATION_VARIABLES`` independently of ``HOME``, so a run
    that carries one could take a hook path or an ignore file from the
    caller. Removing all three keeps the copy the only repository the
    rehearsal touches, keeps the setup commands free of an injected hook
    path, and keeps both gate runs free of caller configuration.
    """
    return {
        name: value
        for name, value in environment.items()
        if not is_untrusted_variable(name)
    }


def gate_environment(
    base: Mapping[str, str],
    minimal_bin: Path,
    pre_commit_home: Path,
    home: Path,
    *,
    isolated: bool,
) -> dict[str, str]:
    """Return the environment for one rehearsal run.

    A job run inherits *base*, minus the untrusted variables, and
    overrides exactly the six gate variables. An isolated run starts from
    nothing and holds exactly those six, the ``env -i`` equivalent that
    catches hooks reading an inherited variable. ``PATH`` is the minimal
    PATH, and ``GIT_ALLOW_PROTOCOL=file`` denies the ``https`` and
    ``ssh`` transports independently of any probe.
    """
    environment = {} if isolated else without_untrusted_variables(base)
    environment.update(
        {
            "PATH": str(minimal_bin),
            "PRE_COMMIT_HOME": str(pre_commit_home),
            "HOME": str(home),
            "LANG": "C.UTF-8",
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    return environment


def fresh_directory(path: Path) -> Path:
    """Remove *path* when it exists and recreate it empty."""
    if path.exists():
        remove_rehearsal_tree(path)
    path.mkdir(parents=True)
    return path


def remove_rehearsal_tree(path: Path) -> None:
    """Remove a rehearsal directory, read-only hook files included.

    virtualenv seeds read-only files into the per-run ``HOME``, so a
    plain ``shutil.rmtree`` can fail on a directory that is not
    writable. Cleanup is best effort: a passing rehearsal still reports
    success, and a stale temporary directory is not a gate failure.
    """
    for root, directories, files in os.walk(path):
        for name in (*directories, *files):
            try:
                os.chmod(os.path.join(root, name), 0o700, follow_symlinks=False)
            except (OSError, NotImplementedError):
                continue
    shutil.rmtree(path, ignore_errors=True)


def require_empty_directory(path: Path) -> None:
    """Fail unless *path* is a directory with no entries.

    ``pre-commit`` must install its hook environments from scratch, so
    an unset or pre-populated ``PRE_COMMIT_HOME`` is not evidence.
    """
    try:
        entries = list(path.iterdir())
    except OSError as error:
        raise RehearsalError(
            f"PRE_COMMIT_HOME is not a directory before the run: {path}"
        ) from error
    if entries:
        raise RehearsalError(f"PRE_COMMIT_HOME is not empty before the run: {path}")


# ── Process helpers ─────────────────────────────────────────────


def empty_hooks_directory(work_root: Path) -> Path:
    """Return the empty directory that setup commands name as hooks path.

    One directory serves the whole rehearsal. A command-line ``-c``
    setting outranks every configuration file, so naming this directory
    stops a global, system, or included ``core.hooksPath`` from running a
    hook during setup. The fresh setup ``HOME`` is created beside it, so
    both empty directories belong to this rehearsal.
    """
    fresh_directory(work_root / SETUP_HOME_DIRECTORY_NAME)
    return fresh_directory(work_root / EMPTY_HOOKS_DIRECTORY_NAME)


def setup_home_directory(hooks_directory: Path) -> Path:
    """Return the empty HOME that every setup git command carries.

    The directory is the sibling of the empty hooks directory, both in the
    rehearsal work root. ``empty_hooks_directory`` clears it for each
    rehearsal; the directory is created here when a caller supplies only
    the hooks directory, so no setup command falls back to the caller's
    home for a global ignore file, template, or attributes file.
    """
    home = hooks_directory.parent / SETUP_HOME_DIRECTORY_NAME
    home.mkdir(parents=True, exist_ok=True)
    return home


def hook_neutralizing_arguments(hooks_directory: Path) -> list[str]:
    """Return the command-line configuration that neutralizes hooks.

    ``core.hooksPath`` names an empty directory, so no hook can run.
    ``core.fsmonitor=`` clears an fsmonitor command that an inherited
    configuration supplied; the empty value is not passed to git as a
    command. A ``-c`` setting outranks the global, system, and included
    configuration, which is why the setup commands carry it.
    """
    return [
        "-c",
        f"core.hooksPath={hooks_directory}",
        "-c",
        "core.fsmonitor=",
    ]


def _run(
    argv: list[str],
    *,
    cwd: Path,
    environment: Mapping[str, str] | None = None,
    setup_home: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one command and capture its output.

    The command never inherits an untrusted variable, from *environment*
    or from this process. When *setup_home* is given, the
    command runs as a setup command: after the strip,
    ``SETUP_CONFIGURATION_ENVIRONMENT`` names empty global and system
    files, and *setup_home* replaces ``HOME`` and ``XDG_CONFIG_HOME``. The
    latter matters because git reads ``$XDG_CONFIG_HOME/git/config``, so
    a caller's ``core.excludesFile`` there could otherwise hide a file
    from ``git add --all``. A setup command that names no *environment*
    also keeps this process's PATH, so it resolves the host git while
    staying free of an injected hook path or caller configuration.
    """
    base = os.environ if environment is None else environment
    command_environment = without_untrusted_variables(base)
    if setup_home is not None:
        command_environment.update(SETUP_CONFIGURATION_ENVIRONMENT)
        command_environment["HOME"] = str(setup_home)
        command_environment["XDG_CONFIG_HOME"] = str(setup_home)
    return subprocess.run(
        argv,
        cwd=str(cwd),
        env=command_environment,
        capture_output=True,
        text=True,
        check=False,
    )


def _git(
    repo_root: Path, *args: str, hooks_directory: Path
) -> subprocess.CompletedProcess[str]:
    """Run one setup git command in *repo_root* with a neutral hook path.

    The command carries the empty setup ``HOME`` and the
    ``SETUP_CONFIGURATION_ENVIRONMENT``, so the caller's global and system
    configuration cannot supply a filter, URL rewrite, hook, pager, or
    transport command.
    """
    return _run(
        ["git", *hook_neutralizing_arguments(hooks_directory), *args],
        cwd=repo_root,
        setup_home=setup_home_directory(hooks_directory),
    )


def _require_git(repo_root: Path, *args: str, hooks_directory: Path) -> None:
    """Run one git command and fail the rehearsal on a non-zero exit."""
    result = _git(repo_root, *args, hooks_directory=hooks_directory)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RehearsalError(
            f"git {' '.join(args)} exited {result.returncode}"
            + (f": {detail}" if detail else "")
        )


# ── Copy preparation ────────────────────────────────────────────


def _require_work_root_outside_checkout(work_root: Path) -> None:
    """Fail when the temporary work root is inside the checkout.

    The rehearsal copies the checkout into *work_root*. If ``TMPDIR``
    places *work_root* inside the checkout, the copy would recurse into
    its own tree while it grows. The check resolves both paths first, so
    a symlink or a relative ``TMPDIR`` cannot hide the overlap.
    """
    checkout = REPO_ROOT.resolve()
    resolved = work_root.resolve()
    if resolved == checkout or checkout in resolved.parents:
        raise ConfigurationError(
            f"the temporary work root {resolved} is inside the checkout "
            f"{checkout}; set TMPDIR to a directory outside the checkout "
            "so the copy does not recurse into itself"
        )


_STATIC_COPY_IGNORE = shutil.ignore_patterns(*COPY_IGNORE_PATTERNS, GIT_DIRECTORY_NAME)


def _ignored_copy_entries(directory: str, names: list[str]) -> set[str]:
    """Return the entries ``copy_repository`` excludes from *directory*.

    ``shutil.ignore_patterns`` matches a basename at any depth, so it
    excludes ``.git``, any entry named ``.worktrees`` at any depth, and
    ``__pycache__`` wherever they occur. A Claude Code session worktree
    lives at ``.claude/worktrees/``: its basename is ``worktrees`` (no
    leading dot), so the basename pattern never matches it, and it is
    host state the same way ``.worktrees/`` is (issue #734). This adds
    a second check: a ``worktrees`` entry is excluded when its parent
    directory is named ``.claude``, which also preserves the rest of
    ``.claude/`` (such as ``settings.json``).
    """
    ignored = _STATIC_COPY_IGNORE(directory, names)
    if (
        Path(directory).name == CLAUDE_DIRECTORY_NAME
        and CLAUDE_WORKTREES_DIRECTORY_NAME in names
    ):
        ignored = set(ignored)
        ignored.add(CLAUDE_WORKTREES_DIRECTORY_NAME)
    return ignored


def copy_repository(source_root: Path, destination: Path) -> None:
    """Copy the working tree, symlinks included, into *destination*.

    The git directory is never copied, for a normal checkout or a linked
    worktree alike: ``materialize_git_directory`` builds a fresh one from
    a clone. A copied ``.git/config`` could carry a local
    ``core.worktree`` or include that redirects a setup command at
    another repository. A nested worktree and a bytecode cache are host
    state, so they are not copied either, nor is a Claude Code session
    worktree at ``.claude/worktrees/`` (issue #734). Submodules are not
    copied: the repository has none. A future submodule needs a test,
    because the copy would otherwise rehearse an absent submodule
    working tree.
    """
    shutil.copytree(
        source_root,
        destination,
        symlinks=True,
        ignore=_ignored_copy_entries,
    )


def materialize_git_directory(
    source_root: Path, destination: Path, *, hooks_directory: Path
) -> None:
    """Give the copy a pristine git directory built from a clone.

    The copy never inherits the source's git directory. A copied
    configuration could hold a local ``core.worktree`` that points a
    ``git reset --hard`` or ``git add --all`` at another working tree, or
    a local ``include`` that supplies ``core.hooksPath``. A fresh clone
    carries none of those settings, so the channel disappears instead of
    being neutralized one key at a time.

    The clone is made without a checkout, so no hook runs for it. Its
    ``HEAD`` is the source's default branch, which is the wrong base for
    a feature-branch working tree, so the copy's ``HEAD`` is set to the
    source's current ``HEAD`` commit and a mixed reset synchronises the
    index without touching the copied working tree.
    """
    history = destination.parent / "rehearsal-history"
    if history.exists():
        remove_rehearsal_tree(history)
    result = _run(
        [
            "git",
            *hook_neutralizing_arguments(hooks_directory),
            "clone",
            "--no-hardlinks",
            "--no-checkout",
            "--quiet",
            str(source_root),
            str(history),
        ],
        cwd=source_root,
        setup_home=setup_home_directory(hooks_directory),
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise ConfigurationError(
            "cannot copy the repository history for the rehearsal"
            + (f": {detail}" if detail else "")
        )
    git_path = destination / GIT_DIRECTORY_NAME
    if git_path.is_dir():
        remove_rehearsal_tree(git_path)
    elif git_path.exists():
        git_path.unlink()
    shutil.move(str(history / GIT_DIRECTORY_NAME), str(git_path))
    remove_rehearsal_tree(history)
    source_head = _git(
        source_root, "rev-parse", "HEAD", hooks_directory=hooks_directory
    )
    sha = source_head.stdout.strip()
    if source_head.returncode != 0 or not sha:
        detail = source_head.stderr.strip() or source_head.stdout.strip()
        raise ConfigurationError(
            f"cannot read the HEAD commit of {source_root}"
            + (f": {detail}" if detail else "")
        )
    # A --no-deref update writes the commit into HEAD itself, so the copy
    # is detached at the source's current commit rather than at the
    # clone's default branch. The mixed reset then writes the index from
    # that commit and leaves the copied working tree, uncommitted edits
    # included, in place.
    _require_git(
        destination,
        "update-ref",
        "--no-deref",
        "HEAD",
        sha,
        hooks_directory=hooks_directory,
    )
    _require_git(destination, "reset", "--quiet", hooks_directory=hooks_directory)


def mirror_origin_remote(
    source_root: Path, destination: Path, *, hooks_directory: Path
) -> None:
    """Point the copy's ``origin`` at the URL the source repository uses.

    The copy's git directory always comes from a clone, and a clone made
    from a linked worktree points ``origin`` at the local source. The
    deny rule allows the ``file`` protocol, so a hook that fetches would
    succeed locally and recreate a remote-tracking ref that CI denies,
    and run 2 would then fail a probe that CI passes. The copy therefore
    keeps the source remote URL, and a hook that fetches meets the same
    denial CI applies. A source without ``origin`` leaves the copy
    without one.
    """
    result = _git(
        source_root, "remote", "get-url", "origin", hooks_directory=hooks_directory
    )
    url = result.stdout.strip()
    if result.returncode == 0 and url:
        _require_git(
            destination,
            "config",
            "remote.origin.url",
            url,
            hooks_directory=hooks_directory,
        )
        return
    _git(destination, "remote", "remove", "origin", hooks_directory=hooks_directory)


_ABSENT_CONFIG_KEY_EXIT = 5

# Settings that make git run a developer's program or work on another
# working tree: core.hooksPath moves the hook directory, core.fsmonitor
# names a command that git runs on demand, and core.worktree points the
# repository at a different working tree. The copy is disposable, so all
# three are removed there.
_UNTRUSTED_COPY_CONFIG_KEYS: tuple[str, ...] = (
    "core.hooksPath",
    "core.fsmonitor",
    "core.worktree",
)


def neutralize_copy_configuration(repo_root: Path, *, hooks_directory: Path) -> None:
    """Remove the copy's hooks and the settings that run a program.

    The clone that ``materialize_git_directory`` makes already supplies a
    pristine configuration, with no local hooks path, include, or
    worktree. This function is a second line of defence: it removes the
    copy's ``.git/hooks`` directory and unsets the three settings that
    could run a command or redirect the working tree before the copy is
    checked out. An absent key is already in the wanted state. Only the
    copy is changed.
    """
    remove_rehearsal_tree(repo_root / GIT_DIRECTORY_NAME / "hooks")
    for key in _UNTRUSTED_COPY_CONFIG_KEYS:
        result = _git(
            repo_root, "config", "--unset-all", key, hooks_directory=hooks_directory
        )
        if result.returncode not in (0, _ABSENT_CONFIG_KEY_EXIT):
            detail = result.stderr.strip() or result.stdout.strip()
            raise RehearsalError(
                f"cannot unset {key} in the rehearsal copy"
                + (f": {detail}" if detail else "")
            )


def stage_source_index_paths(
    source_root: Path, destination: Path, *, hooks_directory: Path
) -> None:
    """Stage the copied content of every path the source tracks.

    The copy's index is reset to the source ``HEAD``, so a path that the
    source tracks in its index but not in ``HEAD`` -- an added or
    force-added file, including one that ``.gitignore`` matches -- is
    absent from the copy's index, and ``pre-commit run --all-files``
    never sees it. The source index is authoritative, so every path it
    lists and the copy holds is staged with ``--force``, which keeps a
    tracked ignored file tracked. A path the source does not track keeps
    normal ignore behaviour: the later ``git add --all`` does not stage
    an untracked ignored file.
    """
    result = _git(source_root, "ls-files", "-z", hooks_directory=hooks_directory)
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RehearsalError(
            f"cannot list the tracked paths of {source_root}"
            + (f": {detail}" if detail else "")
        )
    existing = [
        path
        for path in result.stdout.split("\0")
        if path and os.path.lexists(destination / path)
    ]
    batch_size = 200
    for start in range(0, len(existing), batch_size):
        _require_git(
            destination,
            "add",
            "--force",
            "--",
            *existing[start : start + batch_size],
            hooks_directory=hooks_directory,
        )


def prepare_copy(
    repo_root: Path,
    revision_sha: str | None,
    *,
    hooks_directory: Path,
    source_root: Path | None = None,
) -> None:
    """Check out a detached HEAD and remove the default-branch refs.

    The deletions touch the copy only, so a developer's refs stay
    intact. An absent ref is already in the wanted state. The copy's
    own hooks and hook-running settings are neutralized first, so a
    developer's configuration cannot run a command during the checkout.

    A revision rehearses exactly that committed tree, so untracked and
    ignored files that the copy inherited from the working tree are
    removed first. The default rehearses the working tree, so its new
    files stay, and the source index's tracked paths are carried into
    the copy's index: ``pre-commit run --all-files`` lists tracked files
    only, so a path the source tracks but ``HEAD`` does not (an added or
    force-added file, ignored files included) must be staged. Every
    file is then staged: staging makes a new hook file visible and lets
    the hooks read the working tree instead of a stash of it.
    """
    neutralize_copy_configuration(repo_root, hooks_directory=hooks_directory)
    if revision_sha is not None:
        _require_git(
            repo_root,
            "reset",
            "--hard",
            revision_sha,
            hooks_directory=hooks_directory,
        )
        _require_git(
            repo_root,
            "clean",
            "--force",
            "--force",
            "--quiet",
            "-d",
            "-x",
            hooks_directory=hooks_directory,
        )
    _require_git(repo_root, "checkout", "--detach", hooks_directory=hooks_directory)
    if revision_sha is None:
        stage_source_index_paths(
            repo_root if source_root is None else source_root,
            repo_root,
            hooks_directory=hooks_directory,
        )
    _require_git(repo_root, "add", "--all", hooks_directory=hooks_directory)
    for ref in DEFAULT_BRANCH_REFS:
        if (
            _git(
                repo_root, "rev-parse", "--verify", ref, hooks_directory=hooks_directory
            ).returncode
            == 0
        ):
            _require_git(
                repo_root, "update-ref", "-d", ref, hooks_directory=hooks_directory
            )


def resolve_revision(source_root: Path, revision: str, *, hooks_directory: Path) -> str:
    """Return the commit SHA that *revision* names in *source_root*.

    ``--end-of-options`` keeps an option-like revision from reaching
    git as a flag.
    """
    result = _git(
        source_root,
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{revision}^{{commit}}",
        hooks_directory=hooks_directory,
    )
    sha = result.stdout.strip()
    if result.returncode != 0 or not sha:
        raise ConfigurationError(
            f"revision {revision!r} is not a commit in {source_root}"
        )
    return sha


# ── Toolchain ───────────────────────────────────────────────────


def fullsend_pre_commit_version() -> str:
    """Return the pre-commit version the Fullsend sandbox ships.

    ``scripts/lint.py`` owns the pin. The import happens inside the function,
    branching on ``__package__`` for the same reason
    ``check_gate_invariant_preflight`` does: a bare import does not resolve
    when this module is reached as ``scripts.rehearse_gate``, so the import is
    deferred to resolve via the entry script's base directory fallback instead,
    not to hide it from the gate-invariant checker, which scans a reached
    dependency's imports at every nesting depth (ADR-0005). A branch on
    ``__package__`` keeps an ``ImportError`` raised inside ``scripts/lint``
    from being re-reported as "No module named lint".
    """
    if __package__:
        from scripts.lint import FULLSEND_PRE_COMMIT_VERSION
    else:  # run directly as ``scripts/rehearse_gate.py``
        from lint import FULLSEND_PRE_COMMIT_VERSION
    return FULLSEND_PRE_COMMIT_VERSION


def _is_executable(path: Path) -> bool:
    """Return True when *path* is an executable file."""
    return path.is_file() and os.access(path, os.X_OK)


def install_command() -> str:
    """Return the command that installs the pinned pre-commit version."""
    version = fullsend_pre_commit_version()
    return f'python3 -m pip install "pre-commit=={version}"'


def verify_pre_commit_version(pre_commit: Path, environment: Mapping[str, str]) -> None:
    """Fail unless *pre_commit* is the version the Fullsend sandbox ships.

    The rehearsal proves the gate on that exact version, so a newer or
    older binary proves nothing.
    """
    result = _run(
        [str(pre_commit), "--version"], cwd=REPO_ROOT, environment=environment
    )
    version = result.stdout.strip().split()[-1] if result.stdout.strip() else ""
    pinned = fullsend_pre_commit_version()
    if result.returncode != 0 or version != pinned:
        raise ConfigurationError(
            f"pre-commit at {pre_commit} reports {version or 'no version'}; "
            f"the rehearsal needs the Fullsend pin {pinned}. "
            f"Install it with: {install_command()}"
        )


def resolve_toolchain(
    pre_commit: str | None, python: str | None, work_root: Path
) -> tuple[Path, Path]:
    """Return the ``pre-commit`` and ``python3`` paths for the runs.

    A given ``--pre-commit`` path keeps its own interpreter: the
    ``--python`` path when given, otherwise a sibling ``python3`` in the
    same bin directory. Without ``--pre-commit``, the script builds a
    virtual environment in *work_root* and installs the Fullsend pin
    there, so a developer rehearses the same version CI installs.

    Both paths are made absolute without resolving symlinks. A virtual
    environment's ``python3`` is a symlink to the base interpreter, so
    resolving it would run the base Python, which is not guaranteed to
    have pip or the hook dependencies.
    """
    if pre_commit is not None:
        pre_commit_path = Path(pre_commit).absolute()
        if not _is_executable(pre_commit_path):
            raise ConfigurationError(
                f"--pre-commit {pre_commit} is not an executable file"
            )
        if python is not None:
            python_path = Path(python).absolute()
            if not _is_executable(python_path):
                raise ConfigurationError(f"--python {python} is not an executable file")
        else:
            python_path = pre_commit_path.parent / "python3"
            if not _is_executable(python_path):
                raise ConfigurationError(
                    f"cannot derive python3 from --pre-commit {pre_commit}: "
                    f"{python_path} is not an executable file. Pass --python "
                    "with the interpreter that owns the pre-commit install."
                )
    else:
        version = fullsend_pre_commit_version()
        venv = work_root / "venv"
        _emit(f"Installing pre-commit=={version} into {venv}")
        result = _run([sys.executable, "-m", "venv", str(venv)], cwd=work_root)
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise ConfigurationError(
                "cannot create the rehearsal virtual environment"
                + (f": {detail}" if detail else "")
            )
        pre_commit_path = venv / "bin" / "pre-commit"
        python_path = venv / "bin" / "python3"
        install = _run(
            [
                str(python_path),
                "-m",
                "pip",
                "install",
                f"pre-commit=={version}",
            ],
            cwd=work_root,
        )
        if install.returncode != 0:
            detail = install.stderr.strip() or install.stdout.strip()
            raise ConfigurationError(
                f"cannot install the Fullsend pin {version} into the "
                "rehearsal virtual environment" + (f": {detail}" if detail else "")
            )
    verify_pre_commit_version(pre_commit_path, dict(os.environ))
    return pre_commit_path, python_path


def create_minimal_path(minimal_bin: Path, python3: Path, pre_commit: Path) -> Path:
    """Create the minimal PATH directory with exactly three symlinks.

    The three-tool set is authoritative (see ``MINIMAL_PATH_TOOLS``), so
    a command outside it does not resolve and a hook that needs one
    fails here as it fails in the Fullsend sandbox. The caller chooses
    the directory with ``minimal_bin_directory``, so a virtual
    environment keeps its site-packages.
    """
    host_git = shutil.which("git")
    if host_git is None:
        raise ConfigurationError("cannot find the host git executable")
    fresh_directory(minimal_bin)
    for name, target in (
        ("git", Path(os.path.realpath(host_git))),
        ("python3", python3),
        ("pre-commit", pre_commit),
    ):
        os.symlink(str(target), str(minimal_bin / name))
    return minimal_bin


def minimal_bin_directory(work_root: Path, python3: Path) -> Path:
    """Return the minimal PATH directory for *python3*.

    A virtual environment's ``python3`` is a symlink to the base
    interpreter, and CPython resolves the chain before it reads
    ``pyvenv.cfg``. A ``python3`` symlink that leaves its environment
    directory therefore runs the base interpreter, whose ``sys.prefix``
    is the base install, and the environment's site-packages disappear.
    The gate hooks run ``python3 scripts/...`` and need them: PyYAML is a
    pre-commit dependency. The minimal PATH directory therefore goes
    inside the environment when one is in use, so the symlink stays in
    it. The directory is unique per rehearsal, created with
    ``tempfile.mkdtemp``: a fixed name could reuse a directory the
    caller already held, and cleanup would then remove a directory the
    rehearsal did not create. A plain interpreter has no environment to
    preserve, so the directory stays in *work_root*.
    """
    venv_root = python3.parent.parent
    if (venv_root / VIRTUAL_ENVIRONMENT_MARKER_FILE).exists():
        return Path(tempfile.mkdtemp(dir=venv_root, prefix=GATE_BIN_DIRECTORY_PREFIX))
    return work_root / MINIMAL_BIN_DIRECTORY_NAME


def remove_external_gate_bin(minimal_bin: Path, work_root: Path) -> None:
    """Remove the minimal PATH directory when it sits outside *work_root*.

    ``minimal_bin_directory`` puts the directory inside the caller's
    virtual environment when one supplies the toolchain. The caller's
    environment must not keep a rehearsal artifact, on success or
    failure, so the directory is removed here. A directory inside
    *work_root* needs no separate removal: the work root, or the
    rehearsal virtual environment in it, goes as a whole.
    """
    if work_root in minimal_bin.parents:
        return
    remove_rehearsal_tree(minimal_bin)


# ── Probes ──────────────────────────────────────────────────────


def _ls_remote_succeeds(
    repo_root: Path, environment: Mapping[str, str], *, hooks_directory: Path
) -> bool:
    """Return True when the deny probe reaches the hook repository."""
    return (
        _run(
            [
                "git",
                *hook_neutralizing_arguments(hooks_directory),
                "ls-remote",
                PRE_COMMIT_HOOKS_REPOSITORY,
            ],
            cwd=repo_root,
            environment=environment,
        ).returncode
        == 0
    )


def verify_gate_environment(
    repo_root: Path,
    minimal_bin: Path,
    environment: Mapping[str, str],
    *,
    hooks_directory: Path,
    ls_remote_succeeds: Callable[..., bool] = _ls_remote_succeeds,
) -> None:
    """Fail unless the deny rules and the minimal PATH hold.

    The deny rule establishes the condition; the probe only confirms
    that the rule is active. The ``git ls-remote`` probe does not
    distinguish VCS denial from an invalid repository. ``*_succeeds``
    is injectable so the unit tests can prove both branches without
    network access.
    """
    if ls_remote_succeeds(repo_root, environment, hooks_directory=hooks_directory):
        raise RehearsalError(
            "git ls-remote against github.com succeeded; VCS access is not denied"
        )
    for ref in DEFAULT_BRANCH_REFS:
        result = _run(
            [
                "git",
                *hook_neutralizing_arguments(hooks_directory),
                "rev-parse",
                "--verify",
                ref,
            ],
            cwd=repo_root,
            environment=environment,
        )
        if result.returncode == 0:
            raise RehearsalError(f"{ref} resolves; a default-branch ref is visible")
    for tool in FORBIDDEN_PATH_TOOLS:
        if shutil.which(tool, path=str(minimal_bin)) is not None:
            raise RehearsalError(
                f"{tool} resolves on the minimal PATH; the gate must not need it"
            )


def _create_seed_repository(
    seed: Path,
    environment: Mapping[str, str],
    *,
    hooks_directory: Path,
    run_command: Callable[..., subprocess.CompletedProcess[str]] = _run,
) -> None:
    """Create the one-commit seed repository of the clone control.

    ``-c`` settings apply to the one command, so the control never
    writes a global or repository config. The hook-path setting also
    stops an inherited configuration from running a hook during the
    seed commit. The commands carry the empty setup ``HOME``,
    ``XDG_CONFIG_HOME``, and ``SETUP_CONFIGURATION_ENVIRONMENT``, so the
    caller's global, system, and XDG configuration cannot supply a
    filter, hook, or transport command either.
    """
    fresh_directory(seed)
    (seed / "seed.txt").write_text("seed\n", encoding="utf-8")
    identity = [
        "-c",
        f"user.email={_SEED_USER_EMAIL}",
        "-c",
        f"user.name={_SEED_USER_NAME}",
        "-c",
        "commit.gpgsign=false",
    ]
    for args in (
        ["init", "--quiet", "--initial-branch", "main"],
        [*identity, "add", "seed.txt"],
        [*identity, "commit", "--quiet", "--message", "seed commit"],
    ):
        result = run_command(
            ["git", *hook_neutralizing_arguments(hooks_directory), *args],
            cwd=seed,
            environment=environment,
            setup_home=setup_home_directory(hooks_directory),
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RehearsalError(
                f"cannot create the seed repository: git {args[0]} exited "
                f"{result.returncode}" + (f": {detail}" if detail else "")
            )


def verify_positive_controls(
    control_root: Path,
    python3: Path,
    environment: Mapping[str, str],
    *,
    hooks_directory: Path,
    run_command: Callable[..., subprocess.CompletedProcess[str]] = _run,
) -> None:
    """Prove that local git and PyPI access operate under the deny rule.

    Denial covers network transports only, so a ``file://`` clone must
    succeed, and the gate ``language: python`` hooks install their
    declared dependencies from PyPI, so a ``--no-deps`` download must
    succeed. The download control passes ``--isolated``,
    ``--no-cache-dir``, and an explicit PyPI index URL, so it proves
    PyPI access rather than an inherited package source or cache; the
    gate run's environment is unchanged. Both controls run under the
    restricted PATH. *run_command* is injectable so the unit tests can
    prove the exact commands without network access.
    """
    fresh_directory(control_root)
    seed = control_root / "seed" / "repository"
    _create_seed_repository(
        seed,
        environment,
        hooks_directory=hooks_directory,
        run_command=run_command,
    )

    clone_target = control_root / "clone"
    result = run_command(
        [
            "git",
            *hook_neutralizing_arguments(hooks_directory),
            "clone",
            f"file://{seed}",
            str(clone_target),
        ],
        cwd=control_root,
        environment=environment,
    )
    if result.returncode != 0:
        raise RehearsalError(
            "Positive control failed: git clone over the file protocol did not succeed"
        )
    _emit("Positive control: git clone over the file protocol succeeded")

    download_target = control_root / "pypi"
    result = run_command(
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
            str(download_target),
            "iniconfig",
        ],
        cwd=control_root,
        environment=environment,
    )
    if result.returncode != 0:
        raise RehearsalError(
            "Positive control failed: pip download from PyPI did not succeed"
        )
    _emit("Positive control: pip download from PyPI succeeded")


# ── Runs ────────────────────────────────────────────────────────


def run_gate(
    pre_commit: Path,
    repo_root: Path,
    environment: Mapping[str, str],
    log_path: Path,
    *,
    quiet: bool,
) -> int:
    """Run ``pre-commit run --all-files`` and stream it to the log.

    The hook output is written to *log_path* and, unless *quiet*, to
    stdout at the same time, so a developer sees the run and the skip
    predicate reads the same bytes. The environment is stripped of the
    untrusted variables here as well, so a caller that passes a raw
    environment cannot redirect the gate's own git commands, inject a
    hook path into a hook, or hand the run a caller XDG configuration.
    """
    command = [str(pre_commit), *GATE_RUN_ARGUMENTS]
    with open(log_path, "w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command,
            cwd=str(repo_root),
            env=without_untrusted_variables(environment),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        if process.stdout is None:
            raise RehearsalError("cannot read the pre-commit output")
        with process.stdout:
            for line in process.stdout:
                log.write(line)
                log.flush()
                if not quiet:
                    sys.stdout.write(line)
                    sys.stdout.flush()
        return process.wait()


# ── Entrypoint ──────────────────────────────────────────────────


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        description="Rehearse the gate in the restricted CI environment."
    )
    parser.add_argument(
        "--rev",
        metavar="REV",
        help=(
            "rehearse this committed revision instead of the working tree "
            "(the preflight checks the working tree, not the revision)"
        ),
    )
    parser.add_argument(
        "--pre-commit",
        metavar="PATH",
        help=("use this pre-commit binary; it must report the Fullsend pin"),
    )
    parser.add_argument(
        "--python",
        metavar="PATH",
        help="the python3 that owns --pre-commit (derived when omitted)",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="keep the temporary rehearsal copy after a passing run",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="write the hook output to the log file only",
    )
    parser.add_argument(
        "--no-invariant",
        action="store_true",
        help="skip the ADR-0005 gate invariant preflight check",
    )
    return parser.parse_args(argv)


def _validate_arguments(args: argparse.Namespace) -> None:
    """Fail early on a usage error that needs no rehearsal copy."""
    if args.python is not None and args.pre_commit is None:
        raise ConfigurationError(
            "--python is only used with --pre-commit; without --pre-commit "
            "the rehearsal builds its own virtual environment"
        )


def _run_both_environments(
    pre_commit: Path,
    python3: Path,
    repository: Path,
    minimal_bin: Path,
    work_root: Path,
    base_environment: Mapping[str, str],
    *,
    hooks_directory: Path,
    quiet: bool,
    gate_runner: Callable[..., int] = run_gate,
    environment_verifier: Callable[..., None] = verify_gate_environment,
    control_verifier: Callable[..., None] = verify_positive_controls,
    skip_checker: Callable[[Path], None] = fail_on_skip,
    empty_directory_checker: Callable[[Path], None] = require_empty_directory,
) -> None:
    """Run the gate in the job environment, then in the isolated one.

    Run 1 inherits *base_environment*; run 2 holds only the six gate
    variables. Each run gets its own empty ``HOME`` and
    ``PRE_COMMIT_HOME``, so the runs share no user or hook state. The
    environment probes and the positive controls run before each gate
    run, and the skip check runs after it.

    The collaboration functions are parameters so the unit tests
    can prove the order, the isolation, and the commands without a
    ``pre-commit`` process or network access.
    """
    for index, isolated in enumerate((False, True), start=1):
        home = fresh_directory(work_root / f"home-run-{index}")
        pre_commit_home = fresh_directory(work_root / f"pre-commit-home-run-{index}")
        run_environment = gate_environment(
            base_environment,
            minimal_bin,
            pre_commit_home,
            home,
            isolated=isolated,
        )
        environment_verifier(
            repository, minimal_bin, run_environment, hooks_directory=hooks_directory
        )
        control_verifier(
            work_root / f"controls-run-{index}",
            python3,
            run_environment,
            hooks_directory=hooks_directory,
        )
        empty_directory_checker(pre_commit_home)
        log_path = work_root / f"gate-run-{index}.log"
        _emit(f"Run {index} environment: {'isolated' if isolated else 'job'}")
        exit_code = gate_runner(
            pre_commit,
            repository,
            run_environment,
            log_path,
            quiet=quiet,
        )
        _emit(f"Run {index} log: {log_path}")
        if exit_code != 0:
            raise RehearsalError(f"pre-commit run exited {exit_code}; see {log_path}")
        skip_checker(log_path)


def _rehearse(args: argparse.Namespace, work_root: Path) -> int:
    """Run the two rehearsals inside *work_root*."""
    _require_work_root_outside_checkout(work_root)
    environment = dict(os.environ)
    hooks_directory = empty_hooks_directory(work_root)
    revision_sha = (
        resolve_revision(REPO_ROOT, args.rev, hooks_directory=hooks_directory)
        if args.rev is not None
        else None
    )
    pre_commit, python3 = resolve_toolchain(args.pre_commit, args.python, work_root)

    repository = work_root / "repository"
    copy_repository(REPO_ROOT, repository)
    materialize_git_directory(REPO_ROOT, repository, hooks_directory=hooks_directory)
    mirror_origin_remote(REPO_ROOT, repository, hooks_directory=hooks_directory)
    prepare_copy(
        repository,
        revision_sha,
        hooks_directory=hooks_directory,
        source_root=REPO_ROOT,
    )

    minimal_bin = minimal_bin_directory(work_root, python3)
    try:
        create_minimal_path(minimal_bin, python3, pre_commit)
        _emit(f"Rehearsal copy: {repository}")
        _emit(f"Minimal PATH: {minimal_bin}")

        _run_both_environments(
            pre_commit,
            python3,
            repository,
            minimal_bin,
            work_root,
            environment,
            hooks_directory=hooks_directory,
            quiet=args.quiet,
        )

        _emit(
            "REHEARSAL PASSED: the gate passed in the job and the isolated "
            "environment with no skipped test"
        )
        if args.keep:
            _emit(f"Kept rehearsal copy: {work_root}")
        else:
            remove_rehearsal_tree(work_root)
        return 0
    finally:
        # A passing or failing rehearsal must leave the caller's virtual
        # environment as it found it, so an external gate-bin directory
        # never outlives the run.
        remove_external_gate_bin(minimal_bin, work_root)


def check_gate_invariant_preflight(config_path: Path | None = None) -> int:
    """Run the ADR-0005 gate invariant check and return its exit code.

    ``scripts.check_gate_invariant`` is imported here, not at module import
    time, for the same reason ``fullsend_pre_commit_version`` imports
    ``scripts.lint`` lazily: a bare import does not resolve when this module is
    reached as ``scripts.rehearse_gate``, so the import is deferred to resolve
    via the entry script's base directory fallback instead, not to hide it from
    the gate-invariant checker, which scans a reached dependency's imports at
    every nesting depth (ADR-0005). ``check_gate_invariant.main`` already
    prints one ``ERROR:`` diagnostic per violation to stderr, or a
    ``GATE INVARIANT PASSED`` line to stdout; this function forwards only the
    exit code, against the working tree (``REPO_ROOT``), not a rehearsal copy
    and not the revision named by ``--rev``, since the check must run before
    any copy exists. *config_path* selects a different gate configuration; the
    tests use it to run the check against a synthetic violating configuration.
    If PyYAML is missing from the ambient environment, an ``ERROR:`` message is
    printed to stderr and 2 is returned without raising an unhandled exception;
    2 matches the configuration-error exit code the rest of this module
    uses, since a missing prerequisite is not a gate invariant failure
    (1).
    """
    # Branch on ``__package__`` rather than catch package fallback so that an
    # ambient ``ImportError`` inside ``check_gate_invariant`` is not
    # re-reported as "No module named check_gate_invariant". The call to
    # ``check_gate_invariant_main`` is inside the same ``try`` as the import,
    # not only the import statement, because PyYAML is deferred into
    # ``check_gate_invariant``'s own ``_load_config`` (issue #873): a missing
    # PyYAML now raises ``ImportError`` when ``main`` parses the gate
    # configuration, not when the module is imported. Catch ``ImportError``
    # here so callers get a clean diagnostic when PyYAML is missing instead of
    # an unhandled traceback. Narrow the catch to the PyYAML import itself
    # (``error.name == "yaml"``) so an unrelated broken import inside
    # ``check_gate_invariant`` or one of its dependencies is not misreported as
    # a missing PyYAML.
    try:
        if __package__:
            from scripts.check_gate_invariant import main as check_gate_invariant_main
        else:  # run directly as ``scripts/rehearse_gate.py``
            from check_gate_invariant import main as check_gate_invariant_main
        if config_path is None:
            return check_gate_invariant_main([])
        return check_gate_invariant_main(["--config", str(config_path)])
    except ImportError as error:
        if getattr(error, "name", None) == "yaml":
            print(
                "ERROR: PyYAML is required to run the gate invariant preflight; "
                "install it or pass --no-invariant",
                file=sys.stderr,
            )
            return 2
        raise


def main(argv: list[str] | None = None) -> int:
    """Rehearse the gate and return the process exit code.

    Returns 0 on a passing rehearsal, 1 when the gate invariant
    preflight finds a violation or the rehearsal itself fails, and 2
    for a configuration or invocation error, including a missing
    ``check_gate_invariant_preflight`` prerequisite (e.g. PyYAML absent
    from the ambient ``python3``) so that case is distinguishable from
    a genuine gate invariant failure.
    """
    args = _parse_args(argv)
    try:
        _validate_arguments(args)
    except ConfigurationError as error:
        error_annotation(str(error))
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    if not args.no_invariant:
        invariant_exit_code = check_gate_invariant_preflight()
        if invariant_exit_code == 2:
            error_annotation("gate invariant preflight prerequisite missing")
            return 2
        if invariant_exit_code != 0:
            error_annotation("gate invariant check failed; see the diagnostics above")
            print(
                "ERROR: gate invariant check failed; rehearsal not started",
                file=sys.stderr,
            )
            return 1

    work_root = Path(tempfile.mkdtemp(prefix="protobot-gate-rehearsal."))
    try:
        return _rehearse(args, work_root)
    except ConfigurationError as error:
        error_annotation(str(error))
        print(f"ERROR: {error}", file=sys.stderr)
        remove_rehearsal_tree(work_root)
        return 2
    except RehearsalError as error:
        error_annotation(str(error))
        print(f"ERROR: {error}", file=sys.stderr)
        print(f"Rehearsal copy kept at: {work_root}", file=sys.stderr)
        return 1
    except BaseException:
        # An unexpected error is not evidence about the gate, so the
        # copy is not worth keeping. Remove it and let the error
        # propagate with its own traceback. ConfigurationError and
        # RehearsalError are handled above.
        remove_rehearsal_tree(work_root)
        raise


if __name__ == "__main__":
    sys.exit(main())
